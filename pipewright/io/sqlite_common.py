"""SQLite helpers shared by the source and the sink.

SQLite stores only five storage classes, so logical types are preserved
through the *declared* column type: the sink declares types such as
``DATE`` or ``DECIMAL TEXT`` and the source maps them back.  The declared
names are chosen so that SQLite's affinity rules keep the stored
representation intact (decimals as text, booleans as integers, nested
values as JSON text).
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import decimal
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterator

from ..core.errors import ConfigError, ConnectorError, TypeCoercionError
from ..core.schema import Field, Schema
from ..core.types import DataType, coerce, type_of
from .paths import resolve_path

#: Declared SQLite type written for each logical type.
DECLARED_TYPES: dict[DataType, str] = {
    DataType.BOOL: "BOOLEAN",
    DataType.INT: "INTEGER",
    DataType.FLOAT: "REAL",
    DataType.DECIMAL: "DECIMAL TEXT",
    DataType.STRING: "TEXT",
    DataType.DATE: "DATE",
    DataType.DATETIME: "TIMESTAMP",
    DataType.TIME: "TIME",
    DataType.DURATION: "DURATION",
    DataType.BYTES: "BLOB",
    DataType.LIST: "JSON",
    DataType.MAP: "JSON OBJECT",
    DataType.ANY: "",
    DataType.NULL: "",
}

#: Leading word of a declared type -> logical type (checked before affinity rules).
_DECLARED_WORDS: dict[str, DataType] = {
    "boolean": DataType.BOOL,
    "bool": DataType.BOOL,
    "date": DataType.DATE,
    "timestamp": DataType.DATETIME,
    "datetime": DataType.DATETIME,
    "time": DataType.TIME,
    "duration": DataType.DURATION,
    "interval": DataType.DURATION,
    "decimal": DataType.DECIMAL,
    "numeric": DataType.DECIMAL,
    "money": DataType.DECIMAL,
    "json": DataType.ANY,
    "blob": DataType.BYTES,
    "uuid": DataType.STRING,
}

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote_identifier(name: str) -> str:
    """Quote a table or column name for SQL, doubling embedded double quotes."""
    if not isinstance(name, str) or not name:
        raise ConfigError(f"invalid SQL identifier {name!r}")
    if "\x00" in name:
        raise ConfigError("SQL identifiers cannot contain NUL characters")
    return '"' + name.replace('"', '""') + '"'
