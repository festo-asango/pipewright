"""Write tables into SQLite databases.

Every write runs in a single ``BEGIN IMMEDIATE`` transaction: the table is
created (or dropped and recreated) from the table's schema, rows are
inserted with ``executemany`` in batches, and any failure rolls the whole
write back, leaving the database exactly as it was.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError
from ..core.interfaces import Sink, WriteResult
from ..core.registry import SINKS
from ..core.schema import Schema
from ..core.table import Table
from ..core.types import DataType
from .base import InheritedOptions, check_cancelled, check_choice, record_write
from .sqlite_common import (
    connect,
    database_path,
    declared_type,
    quote_identifier,
    quote_table,
    table_exists,
    table_schema,
    to_sqlite,
)

MODES = ("append", "replace", "truncate", "upsert", "error")
_UPSERT_MIN_VERSION = (3, 24, 0)


def create_table_sql(
    table: str,
    schema: Schema,
    *,
    key: Sequence[str] = (),
    column_types: Mapping[str, str] | None = None,
    if_not_exists: bool = False,
) -> str:
    """``CREATE TABLE`` statement for ``schema`` with an optional primary key."""
    if not len(schema):
        raise ConnectorError(f"cannot create table {table!r} without columns")
    overrides = dict(column_types or {})
    definitions = []
    for field in schema:
        sql_type = overrides.get(field.name, declared_type(field.dtype))
        parts = [quote_identifier(field.name)]
        if sql_type:
            parts.append(sql_type)
        if not field.nullable or field.name in key:
            parts.append("NOT NULL")
        definitions.append(" ".join(parts))
    if key:
        definitions.append("PRIMARY KEY (" + ", ".join(quote_identifier(k) for k in key) + ")")
    clause = "IF NOT EXISTS " if if_not_exists else ""
    return f"CREATE TABLE {clause}{quote_table(table)} (\n  " + ",\n  ".join(definitions) + "\n)"


def _index_name(table: str, columns: Sequence[str], prefix: str) -> str:
    raw = "_".join([prefix, table, *columns])
    return re.sub(r"[^A-Za-z0-9_]", "_", raw)


@SINKS.register(aliases=("sqlite3",))
class SqliteSink(InheritedOptions, Sink):
    """Write a table into a SQLite table.

    ``mode``:

    ``append``
        Insert rows, creating the table if needed (default).
    ``replace``
        Drop the table and recreate it from the table's schema.
    ``truncate``
        Delete existing rows but keep the table definition.
    ``upsert``
        Insert or update rows matched on the ``key`` columns.
    ``error``
        Fail if the table already exists.

    ``key`` becomes the primary key of created tables.  ``add_columns``
    extends an existing table with new columns instead of failing;
    ``column_types`` overrides declared SQL types; ``indexes`` lists columns
    (or column lists) to index after loading.
    """

    name = "sqlite"

    def __init__(
        self,
        path: Any,
        *,
        table: str,
        mode: str = "append",
        key: str | Sequence[str] | None = None,
        create: bool = True,
        add_columns: bool = False,
        column_types: Mapping[str, str] | None = None,
        indexes: Sequence[str | Sequence[str]] | None = None,
        batch_size: int = 1000,
        timeout: float = 30.0,
    ) -> None:
        if not table or not isinstance(table, str):
            raise ConfigError("sqlite sink needs a 'table' name")
        self.path = path
        self.table = table
        self.mode = check_choice("mode", str(mode).lower(), MODES)
        self.key = [key] if isinstance(key, str) else list(key or [])
        if self.mode == "upsert" and not self.key:
            raise ConfigError("mode='upsert' requires 'key' columns")
        self.create = bool(create)
        self.add_columns = bool(add_columns)
        self.column_types = dict(column_types or {})
        self.indexes = [[item] if isinstance(item, str) else list(item) for item in (indexes or [])]
        if not isinstance(batch_size, int) or batch_size <= 0:
            raise ConfigError("batch_size must be a positive integer")
        self.batch_size = batch_size
        self.timeout = float(timeout)

    # -- table preparation ---------------------------------------------------

    def _prepare(self, connection: sqlite3.Connection, schema: Schema) -> Schema:
        """Create, replace or extend the target table; return its effective schema."""
        exists = table_exists(connection, self.table)
        if exists and self.mode == "error":
            raise ConnectorError(f"table {self.table!r} already exists", details={"table": self.table})
        if exists and self.mode == "replace":
            connection.execute(f"DROP TABLE {quote_table(self.table)}")
            exists = False
        if not exists:
            if not self.create:
                raise ConnectorError(f"table {self.table!r} does not exist and create=False", details={"table": self.table})
            connection.execute(create_table_sql(self.table, schema, key=self.key, column_types=self.column_types))
            return schema
        existing = table_schema(connection, self.table)
        missing = [field for field in schema if field.name not in existing]
        if missing:
            if not self.add_columns:
                names = [field.name for field in missing]
                raise ConnectorError(
                    f"table {self.table!r} has no column(s) {', '.join(names)}; set add_columns=True to add them",
                    details={"table": self.table, "missing": names},
                )
            for field in missing:
                sql_type = self.column_types.get(field.name, declared_type(field.dtype))
                connection.execute(
                    f"ALTER TABLE {quote_table(self.table)} ADD COLUMN {quote_identifier(field.name)} {sql_type}".rstrip()
                )
                existing = existing.append(field)
        if self.mode == "truncate":
            connection.execute(f"DELETE FROM {quote_table(self.table)}")
        if self.mode == "upsert":
            self._ensure_unique_key(connection)
        return existing

    def _ensure_unique_key(self, connection: sqlite3.Connection) -> None:
        name = _index_name(self.table, self.key, "ux")
        columns = ", ".join(quote_identifier(k) for k in self.key)
        try:
            connection.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {quote_identifier(name)} ON {quote_table(self.table)} ({columns})")
        except sqlite3.IntegrityError as exc:
            raise ConnectorError(
                f"cannot upsert into {self.table!r}: existing rows are not unique on {', '.join(self.key)}",
                details={"table": self.table, "key": self.key},
            ) from exc

    # -- statements ------------------------------------------------------------

    def insert_sql(self, columns: Sequence[str]) -> str:
        """``INSERT`` (or upsert) statement for ``columns``."""
        names = ", ".join(quote_identifier(c) for c in columns)
        placeholders = ", ".join("?" for _ in columns)
        if self.mode != "upsert":
            return f"INSERT INTO {quote_table(self.table)} ({names}) VALUES ({placeholders})"
        if sqlite3.sqlite_version_info < _UPSERT_MIN_VERSION:
            return f"INSERT OR REPLACE INTO {quote_table(self.table)} ({names}) VALUES ({placeholders})"
        conflict = ", ".join(quote_identifier(k) for k in self.key)
        updates = [c for c in columns if c not in self.key]
        if not updates:
            action = "DO NOTHING"
        else:
            action = "DO UPDATE SET " + ", ".join(f"{quote_identifier(c)} = excluded.{quote_identifier(c)}" for c in updates)
        return (
            f"INSERT INTO {quote_table(self.table)} ({names}) VALUES ({placeholders}) "
            f"ON CONFLICT ({conflict}) {action}"
        )

    def _parameters(self, table: Table, target_schema: Schema) -> list[tuple[Any, ...]]:
        columns = table.columns
        types = []
        for name in columns:
            field = target_schema.get(name)
            dtype = field.dtype if field is not None and field.dtype is not DataType.ANY else table.schema.field(name).dtype
            types.append(dtype)
        key_positions = [columns.index(k) for k in self.key] if self.mode == "upsert" else []
        rows = []
        for number, row in enumerate(table.rows, start=1):
            values = tuple(to_sqlite(row[name], dtype) for name, dtype in zip(columns, types))
            for position in key_positions:
                if values[position] is None:
                    raise ConnectorError(
                        f"row {number}: key column {columns[position]!r} is null; upserts need complete keys",
                        details={"row": number, "column": columns[position]},
                    )
            rows.append(values)
        return rows

    # -- Sink API ----------------------------------------------------------------

    def write(self, table: Table, ctx: Any = None) -> WriteResult:
        table.schema.require(self.key)
        location = database_path(self.path, ctx)
        with connect(self.path, ctx, timeout=self.timeout) as connection:
            before = connection.total_changes
            try:
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise ConnectorError(f"cannot lock database {location}: {exc}", details={"path": location}) from exc
            try:
                target_schema = self._prepare(connection, table.schema)
                parameters = self._parameters(table, target_schema)
                statement = self.insert_sql(table.columns)
                for start in range(0, len(parameters), self.batch_size):
                    check_cancelled(ctx)
                    connection.executemany(statement, parameters[start:start + self.batch_size])
                for columns in self.indexes:
                    unknown = [c for c in columns if c not in target_schema]
                    if unknown:
                        raise ConnectorError(f"cannot index unknown column(s) {', '.join(unknown)}", details={"table": self.table})
                    index = _index_name(self.table, columns, "ix")
                    connection.execute(
                        f"CREATE INDEX IF NOT EXISTS {quote_identifier(index)} ON {quote_table(self.table)} "
                        f"({', '.join(quote_identifier(c) for c in columns)})"
                    )
                connection.execute("COMMIT")
            except BaseException as exc:
                connection.execute("ROLLBACK")
                if isinstance(exc, sqlite3.Error):
                    raise ConnectorError(
                        f"writing to table {self.table!r} failed: {exc}", details={"table": self.table, "path": location}
                    ) from exc
                raise
            changes = connection.total_changes - before
        record_write(ctx, self.name, len(table))
        return WriteResult(
            len(table),
            f"{location}#{self.table}",
            None,
            {"table": self.table, "mode": self.mode, "changes": changes},
        )

    def describe(self) -> dict[str, Any]:
        return {"type": self.name, "path": str(self.path), "table": self.table, "mode": self.mode}
