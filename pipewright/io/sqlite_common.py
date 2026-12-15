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


def quote_table(name: str) -> str:
    """Quote ``table`` or ``schema.table`` (only plain identifiers are split)."""
    schema, dot, table = name.partition(".")
    if dot and _IDENTIFIER_RE.match(schema) and _IDENTIFIER_RE.match(table):
        return f"{quote_identifier(schema)}.{quote_identifier(table)}"
    return quote_identifier(name)


def declared_type(dtype: DataType) -> str:
    """Declared SQLite column type for a logical type."""
    return DECLARED_TYPES.get(dtype, "")


def dtype_from_declared(declared: str | None) -> DataType:
    """Logical type for a declared SQLite column type.

    Known names (including the ones this package writes) map exactly; other
    declarations follow SQLite's affinity rules, so ``VARCHAR(20)`` is a
    string and ``BIGINT`` an integer.
    """
    if not declared:
        return DataType.ANY
    text = declared.strip().lower()
    if text == "json object":
        return DataType.MAP
    if text == "json":
        return DataType.LIST
    word = re.split(r"[\s(]", text, maxsplit=1)[0]
    if word in _DECLARED_WORDS:
        return _DECLARED_WORDS[word]
    if "int" in text:
        return DataType.INT
    if any(token in text for token in ("char", "clob", "text")):
        return DataType.STRING
    if any(token in text for token in ("real", "floa", "doub")):
        return DataType.FLOAT
    if "blob" in text:
        return DataType.BYTES
    try:
        return DataType.parse(word)
    except TypeCoercionError:
        return DataType.DECIMAL


def to_sqlite(value: Any, dtype: DataType) -> Any:
    """Convert a Python value to what is stored for a column of ``dtype``."""
    if value is None:
        return None
    if dtype is DataType.BOOL:
        return int(bool(value))
    if dtype is DataType.DECIMAL:
        return str(value)
    if dtype in (DataType.DATE, DataType.DATETIME, DataType.TIME):
        return value.isoformat() if hasattr(value, "isoformat") else str(value)
    if dtype is DataType.DURATION:
        return value.total_seconds() if isinstance(value, _dt.timedelta) else value
    if dtype in (DataType.LIST, DataType.MAP):
        return json.dumps(value, default=str)
    return storable(value)


def storable(value: Any) -> Any:
    """Make an arbitrary value storable when the column type is unknown."""
    if value is None or isinstance(value, (int, float, str, bytes)):
        return value
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, default=str)
    if isinstance(value, bytearray):
        return bytes(value)
    return str(value)


def from_sqlite(value: Any, dtype: DataType) -> Any:
    """Convert a stored value back to the logical type ``dtype``."""
    if value is None or dtype is DataType.ANY:
        return value
    if dtype in (DataType.LIST, DataType.MAP) and isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return coerce(value, dtype)
    return coerce(value, dtype)


def infer_column_type(values: list[Any]) -> DataType:
    """Logical type for values returned by SQLite when no declaration exists."""
    result = DataType.NULL
    for value in values:
        current = type_of(value)
        if result is DataType.NULL:
            result = current
        elif current is not DataType.NULL and current is not result:
            if {result, current} <= {DataType.INT, DataType.FLOAT}:
                result = DataType.FLOAT
            else:
                return DataType.ANY
    return DataType.ANY if result is DataType.NULL else result


def database_path(path: Any, ctx: Any = None) -> str:
    """Resolve a database location; ``:memory:`` and ``file:`` URIs pass through."""
    raw = str(path)
    if raw == ":memory:" or raw.startswith("file:"):
        return raw
    return str(resolve_path(raw, ctx))


@contextlib.contextmanager
def connect(path: Any, ctx: Any = None, *, timeout: float = 30.0, must_exist: bool = False) -> Iterator[sqlite3.Connection]:
    """Open a connection in autocommit mode (transactions are explicit).

    ``must_exist`` refuses to create a new empty database file, which would
    otherwise silently happen for a mistyped source path.
    """
    location = database_path(path, ctx)
    is_uri = location.startswith("file:")
    if must_exist and not is_uri and location != ":memory:" and not Path(location).is_file():
        raise ConnectorError(f"database not found: {location}", details={"path": location})
    if not is_uri and location != ":memory:":
        Path(location).parent.mkdir(parents=True, exist_ok=True)
    try:
        connection = sqlite3.connect(location, timeout=timeout, uri=is_uri, isolation_level=None)
    except sqlite3.Error as exc:
        raise ConnectorError(f"cannot open database {location}: {exc}", details={"path": location}) from exc
    try:
        yield connection
    finally:
        connection.close()


def table_exists(connection: sqlite3.Connection, table: str) -> bool:
    """Whether a table or view called ``table`` exists."""
    schema, dot, name = table.partition(".")
    master = f"{quote_identifier(schema)}.sqlite_master" if dot and _IDENTIFIER_RE.match(schema) else "sqlite_master"
    lookup = name if dot and _IDENTIFIER_RE.match(schema) else table
    row = connection.execute(
        f"SELECT 1 FROM {master} WHERE type IN ('table', 'view') AND name = ?", (lookup,)
    ).fetchone()
    return row is not None


def table_schema(connection: sqlite3.Connection, table: str) -> Schema:
    """Logical schema of an existing table from ``PRAGMA table_info``."""
    rows = connection.execute(f"PRAGMA table_info({quote_table(table)})").fetchall()
    if not rows:
        raise ConnectorError(f"table {table!r} does not exist", details={"table": table})
    fields = []
    for _cid, name, declared, notnull, _default, _pk in rows:
        fields.append(Field(name, dtype_from_declared(declared), nullable=not notnull))
    return Schema(fields)


def list_tables(path: Any, ctx: Any = None) -> list[str]:
    """Names of the user tables and views in a database file."""
    with connect(path, ctx, must_exist=True) as connection:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    return [row[0] for row in rows]
