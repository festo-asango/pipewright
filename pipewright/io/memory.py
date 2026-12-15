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
