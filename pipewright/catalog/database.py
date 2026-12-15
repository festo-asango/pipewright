"""Thread-safe wrapper around the catalog's SQLite connection.

:class:`CatalogDatabase` owns one connection in autocommit mode and adds:

* schema migration on open,
* :meth:`transaction` blocks that nest through savepoints,
* query helpers returning :class:`sqlite3.Row` objects,
* translation of :class:`sqlite3.Error` into :class:`CatalogError` with the
  failing statement attached.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from ..core.errors import CatalogError
from .migrations import MIGRATIONS, Migration, applied_migrations, current_version, migrate

MEMORY = ":memory:"


class CatalogDatabase:
    """A catalog database file (or ``":memory:"``)."""

    def __init__(
        self,
        path: str | os.PathLike[str] = MEMORY,
        *,
        auto_migrate: bool = True,
        timeout: float = 10.0,
        migrations: Sequence[Migration] = MIGRATIONS,
    ) -> None:
        self.path = str(path)
        self.migrations = tuple(migrations)
        if self.path != MEMORY:
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        try:
            self._conn = sqlite3.connect(
                self.path, timeout=timeout, isolation_level=None, check_same_thread=False
            )
        except sqlite3.Error as exc:
            raise CatalogError(f"cannot open catalog {self.path}: {exc}", details={"path": self.path}) from exc
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._depth = 0
        self._closed = False
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != MEMORY:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        if auto_migrate:
            self.migrate()

    # -- lifecycle ---------------------------------------------------------------

    def migrate(self, target: int | None = None) -> list[int]:
        """Bring the schema up to ``target`` (default: latest)."""
        with self._lock:
            return migrate(self._conn, target=target, migrations=self.migrations)

    @property
    def schema_version(self) -> int:
        with self._lock:
            return current_version(self._conn)

    def migration_history(self) -> list[dict[str, object]]:
        with self._lock:
            return applied_migrations(self._conn)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

    def __enter__(self) -> "CatalogDatabase":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"CatalogDatabase({self.path!r})"

    # -- transactions -------------------------------------------------------------

    @contextlib.contextmanager
    def transaction(self) -> Iterator["CatalogDatabase"]:
        """Atomic block; nested blocks become savepoints.

        The lock is held for the whole block so concurrent threads cannot
        interleave statements inside another thread's transaction.
        """
        with self._lock:
            self._check_open()
            depth = self._depth
            savepoint = f"sp_{depth}"
            self._raw("BEGIN IMMEDIATE" if depth == 0 else f"SAVEPOINT {savepoint}")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if depth == 0:
                    self._raw("ROLLBACK")
                else:
                    self._raw(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    self._raw(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                self._depth -= 1
                self._raw("COMMIT" if depth == 0 else f"RELEASE SAVEPOINT {savepoint}")

    @property
    def in_transaction(self) -> bool:
        return self._depth > 0

    # -- statements ------------------------------------------------------------------

    def _check_open(self) -> None:
        if self._closed:
            raise CatalogError(f"catalog {self.path} is closed", details={"path": self.path})

    def _raw(self, sql: str) -> None:
        try:
            self._conn.execute(sql)
        except sqlite3.Error as exc:
            raise CatalogError(f"catalog transaction control failed: {exc}", details={"sql": sql}) from exc

    def execute(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Cursor:
        """Run one statement and return its cursor."""
        with self._lock:
            self._check_open()
            try:
                return self._conn.execute(sql, params)
            except sqlite3.IntegrityError as exc:
                raise CatalogError(f"catalog constraint violated: {exc}", details={"sql": _short(sql)}) from exc
            except sqlite3.Error as exc:
                raise CatalogError(f"catalog query failed: {exc}", details={"sql": _short(sql)}) from exc

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> int:
        """Run a statement for each parameter row; returns affected rows."""
        with self._lock:
            self._check_open()
            try:
                cursor = self._conn.executemany(sql, rows)
            except sqlite3.Error as exc:
                raise CatalogError(f"catalog batch failed: {exc}", details={"sql": _short(sql)}) from exc
            return cursor.rowcount

    def query(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] = (), default: Any = None) -> Any:
        row = self.query_one(sql, params)
        return row[0] if row is not None and row[0] is not None else default

    def table_counts(self) -> dict[str, int]:
        """Row count of every catalog table (migration bookkeeping excluded)."""
        names = [
            row["name"]
            for row in self.query(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' AND name != 'schema_migrations' ORDER BY name"
            )
        ]
        return {name: int(self.scalar(f'SELECT COUNT(*) FROM "{name}"', default=0)) for name in names}

    def vacuum(self) -> None:
        """Reclaim free pages (not allowed inside a transaction)."""
        if self.in_transaction:
            raise CatalogError("cannot VACUUM inside a transaction")
        self.execute("VACUUM")


def _short(sql: str, limit: int = 160) -> str:
    flat = " ".join(sql.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."
