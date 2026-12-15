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
