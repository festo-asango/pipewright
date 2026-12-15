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
