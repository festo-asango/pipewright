"""In-process sources and sinks.

:class:`MemorySource` serves rows or a :class:`Table` held in memory and
:class:`MemorySink` collects the tables written to it.  Sinks configured with
a ``key`` publish into a process-wide store that a ``memory`` source with the
same key reads back, which lets pipelines hand data between steps (and tests
inspect results) without touching the file system.  :class:`InlineSource`
takes rows directly from configuration, coercing the strings TOML and JSON
configs tend to contain.
"""

from __future__ import annotations

import threading
from typing import Any, ClassVar, Iterator, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError
from ..core.interfaces import Sink, Source, WriteResult
from ..core.registry import SINKS, SOURCES
from ..core.schema import Schema
from ..core.table import Table
from .base import InheritedOptions, concat_tables, record_read, record_write
from .sidecar import parse_schema
from .values import coerce_rows


class MemoryStore:
    """Thread-safe mapping of keys to lists of tables."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tables: dict[str, list[Table]] = {}

    def append(self, key: str, table: Table) -> None:
        with self._lock:
            self._tables.setdefault(key, []).append(table)

    def replace(self, key: str, table: Table) -> None:
        with self._lock:
            self._tables[key] = [table]

    def get(self, key: str) -> Table:
        """All tables stored under ``key`` concatenated into one."""
        with self._lock:
            tables = list(self._tables.get(key, ()))
        if not tables:
            available = ", ".join(sorted(self._tables)) or "none"
            raise ConnectorError(f"nothing stored in memory under {key!r} (available: {available})", details={"key": key})
        return concat_tables(tables)

    def keys(self) -> list[str]:
        with self._lock:
            return sorted(self._tables)

    def __contains__(self, key: object) -> bool:
        with self._lock:
            return key in self._tables

    def discard(self, key: str) -> None:
        with self._lock:
            self._tables.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._tables.clear()


#: Process-wide store shared by keyed memory sources and sinks.
STORE = MemoryStore()


def _rows_from_sequences(rows: Sequence[Any], columns: Sequence[str] | None) -> list[dict[str, Any]]:
    """Accept rows as mappings or as positional sequences paired with ``columns``."""
    result: list[dict[str, Any]] = []
    for number, row in enumerate(rows, start=1):
        if isinstance(row, Mapping):
            result.append(dict(row))
        elif isinstance(row, (list, tuple)):
            if columns is None:
                raise ConfigError("positional rows need 'columns' to name their values")
            if len(row) != len(columns):
                raise ConfigError(f"row {number} has {len(row)} values but {len(columns)} columns are defined")
            result.append(dict(zip(columns, row)))
        else:
            raise ConfigError(f"row {number} must be a mapping or a list, got {type(row).__name__}")
    return result


@SOURCES.register()
class MemorySource(InheritedOptions, Source):
    """Serve a table held in memory.

    Give exactly one of ``table`` (a :class:`Table`), ``rows`` (mappings, or
    sequences together with ``columns``) or ``key`` (read what a keyed
    :class:`MemorySink` stored).  ``schema`` types the rows; without it the
    schema is inferred.
    """

    name = "memory"
    path_option: ClassVar[str] = "key"

    def __init__(
        self,
        rows: Sequence[Any] | None = None,
        *,
        table: Table | None = None,
        key: str | None = None,
        columns: Sequence[str] | None = None,
        schema: Any = None,
    ) -> None:
        given = [name for name, value in (("rows", rows), ("table", table), ("key", key)) if value is not None]
        if len(given) != 1:
            raise ConfigError("memory source needs exactly one of 'rows', 'table' or 'key'", details={"given": given})
        if table is not None and not isinstance(table, Table):
            raise ConfigError("'table' must be a Table instance")
        self.key = key
        self.explicit_schema = parse_schema(schema)
        self._table: Table | None = table
        if rows is not None:
            self._table = self._build(_rows_from_sequences(rows, columns))
        if self._table is not None and self.explicit_schema is not None and self._table.schema != self.explicit_schema:
            self._table = self._table.with_schema(self.explicit_schema)

    def _build(self, rows: list[dict[str, Any]]) -> Table:
        if self.explicit_schema is not None:
            return Table(self.explicit_schema, list(coerce_rows(rows, self.explicit_schema, source="memory")), validate=False)
        return Table.from_rows(rows)

    def current(self) -> Table:
        """The table this source currently serves."""
        if self._table is not None:
            return self._table
        assert self.key is not None
        table = STORE.get(self.key)
        if self.explicit_schema is not None and table.schema != self.explicit_schema:
            table = table.with_schema(self.explicit_schema)
        return table

    def read(self, ctx: Any = None) -> Table:
        table = self.current()
        record_read(ctx, self.name, len(table))
        return table

    def iter_batches(self, batch_size: int = 10_000, ctx: Any = None) -> Iterator[Table]:
        table = self.current()
        record_read(ctx, self.name, len(table))
        if not table:
            yield table
            return
        yield from table.batches(batch_size)

    def schema(self) -> Schema | None:
        if self._table is not None:
            return self._table.schema
        return self.explicit_schema

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {"type": self.name}
        if self.key is not None:
            info["key"] = self.key
        elif self._table is not None:
            info["rows"] = len(self._table)
        return info


@SINKS.register()
class MemorySink(InheritedOptions, Sink):
    """Collect written tables in memory.

    Every write is kept in :attr:`tables`; :attr:`result` concatenates them.
    With a ``key`` the data is also published to the shared store, replacing
    earlier content (``mode="overwrite"``) or adding to it (``append``).
    """

    name = "memory"
    path_option: ClassVar[str] = "key"

    def __init__(self, key: str | None = None, *, mode: str = "append") -> None:
        if mode not in ("append", "overwrite"):
            raise ConfigError(f"invalid memory sink mode {mode!r}; expected 'append' or 'overwrite'")
        self.key = key
        self.mode = mode
        self.tables: list[Table] = []

    def write(self, table: Table, ctx: Any = None) -> WriteResult:
        if self.mode == "overwrite":
            self.tables = [table]
        else:
            self.tables.append(table)
        if self.key is not None:
            (STORE.replace if self.mode == "overwrite" else STORE.append)(self.key, table)
        record_write(ctx, self.name, len(table))
        return WriteResult(len(table), f"memory:{self.key}" if self.key else "memory", None, {"writes": len(self.tables)})

    @property
    def result(self) -> Table:
        """Everything written so far, concatenated."""
        return concat_tables(self.tables)

    @property
    def rows_written(self) -> int:
        return sum(len(t) for t in self.tables)

    def clear(self) -> None:
        """Forget collected tables (and the shared entry, if keyed)."""
        self.tables = []
        if self.key is not None:
            STORE.discard(self.key)


@SOURCES.register(aliases=("values", "rows"))
class InlineSource(InheritedOptions, Source):
    """Rows written directly in a pipeline configuration.

    ``rows`` holds mappings or positional lists (with ``columns``).  Typing
    follows ``schema`` when given; otherwise, with ``parse_strings`` (the
    default) string values such as ``"2024-01-31"`` or ``"42"`` are inferred
    and converted, since configuration formats often quote everything.
    """

    name = "inline"

    def __init__(
        self,
        rows: Sequence[Any],
        *,
        columns: Sequence[str] | None = None,
        schema: Any = None,
        parse_strings: bool = True,
    ) -> None:
        if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
            raise ConfigError("inline source 'rows' must be a list")
        self.rows = _rows_from_sequences(rows, columns)
        self.columns = list(columns) if columns is not None else None
        self.explicit_schema = parse_schema(schema)
        self.parse_strings = bool(parse_strings)
        self._table = self._build()

    def _build(self) -> Table:
        schema = self.explicit_schema
        if schema is None:
            schema = Schema.infer(self.rows, parse_strings=self.parse_strings, sample=None)
            if self.columns is not None:
                schema = schema.select([c for c in self.columns if c in schema]) if len(schema) else schema
        if not len(schema) and self.columns:
            schema = Schema.of(**{c: "any" for c in self.columns})
        return Table(schema, list(coerce_rows(self.rows, schema, source="inline")), validate=False)

    def read(self, ctx: Any = None) -> Table:
        record_read(ctx, self.name, len(self._table))
        return self._table

    def schema(self) -> Schema | None:
        return self._table.schema
