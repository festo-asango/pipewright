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
