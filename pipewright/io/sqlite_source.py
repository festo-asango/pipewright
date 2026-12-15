"""Read tables or query results from SQLite databases."""

from __future__ import annotations

import sqlite3
from typing import Any, Iterator, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError
from ..core.interfaces import Source
from ..core.registry import SOURCES
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType
from .base import InheritedOptions, check_cancelled, check_non_negative, record_read
from .sidecar import parse_schema
from .sqlite_common import (
    connect,
    database_path,
    from_sqlite,
    infer_column_type,
    quote_identifier,
    quote_table,
    table_exists,
    table_schema,
)
from .values import unique_names


@SOURCES.register(aliases=("sqlite3",))
class SqliteSource(InheritedOptions, Source):
    """Read a table (optionally filtered and ordered) or an arbitrary query.

    ``table`` and ``query`` are mutually exclusive.  With ``table``,
    ``columns`` selects columns, ``where`` adds a SQL condition (use ``?`` or
    ``:name`` placeholders bound from ``params``) and ``order_by`` sorts.
    Column types come from the declared table types (see
    :mod:`pipewright.io.sqlite_common`); query results are typed from their
    values unless ``schema`` is given.
    """

    name = "sqlite"

    def __init__(
        self,
        path: Any,
        *,
        table: str | None = None,
        query: str | None = None,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
        columns: Sequence[str] | None = None,
        where: str | None = None,
        order_by: str | Sequence[str] | None = None,
        schema: Any = None,
        limit: int | None = None,
        timeout: float = 30.0,
    ) -> None:
        if (table is None) == (query is None):
            raise ConfigError("sqlite source needs exactly one of 'table' or 'query'")
        if query is not None and (columns or where or order_by):
            raise ConfigError("'columns', 'where' and 'order_by' only apply together with 'table'")
        if params is not None and (isinstance(params, str) or not isinstance(params, (Sequence, Mapping))):
            raise ConfigError("params must be a list of positional values or a mapping of named values")
        self.path = path
        self.table = table
        self.query = query
        self.params = params
        self.columns = list(columns) if columns else None
        self.where = where
        self.order_by = [order_by] if isinstance(order_by, str) else list(order_by or [])
        self.explicit_schema = parse_schema(schema)
        self.limit = check_non_negative("limit", limit)
        self.timeout = float(timeout)

    def sql(self) -> tuple[str, Sequence[Any] | Mapping[str, Any]]:
        """The statement and parameters this source executes."""
        params: Sequence[Any] | Mapping[str, Any] = self.params if self.params is not None else ()
        if self.query is not None:
            statement = self.query.strip().rstrip(";")
            if self.limit is not None:
                statement = f"SELECT * FROM ({statement}) LIMIT {self.limit}"
            return statement, params
        assert self.table is not None
        selected = ", ".join(quote_identifier(c) for c in self.columns) if self.columns else "*"
        statement = f"SELECT {selected} FROM {quote_table(self.table)}"
        if self.where:
            statement += f" WHERE {self.where}"
        if self.order_by:
            statement += " ORDER BY " + ", ".join(_order_term(term) for term in self.order_by)
        if self.limit is not None:
            statement += f" LIMIT {self.limit}"
        return statement, params

    def _declared_schema(self, connection: sqlite3.Connection) -> Schema | None:
        if self.explicit_schema is not None:
            return self.explicit_schema
        if self.table is None:
            return None
        if not table_exists(connection, self.table):
            raise ConnectorError(
                f"table {self.table!r} not found in {database_path(self.path)}",
                details={"table": self.table, "path": str(self.path)},
            )
        declared = table_schema(connection, self.table)
        return declared.select(self.columns) if self.columns else declared
