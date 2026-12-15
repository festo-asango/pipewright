"""Logical data types and value coercion.

pipewright keeps values as plain Python objects.  A :class:`DataType`
describes the *logical* type of a column and knows how to coerce arbitrary
input (usually strings from text formats) into the canonical Python
representation:

=========  ==========================
DataType   Python representation
=========  ==========================
NULL       ``None``
BOOL       ``bool``
INT        ``int``
FLOAT      ``float``
DECIMAL    ``decimal.Decimal``
STRING     ``str``
DATE       ``datetime.date``
DATETIME   ``datetime.datetime``
TIME       ``datetime.time``
DURATION   ``datetime.timedelta``
BYTES      ``bytes``
LIST       ``list``
MAP        ``dict``
ANY        any object
=========  ==========================
"""

from __future__ import annotations

import base64
import datetime as _dt
import decimal
import enum
import json
import math
import re
from typing import Any, Callable, Iterable

from .errors import TypeCoercionError

TRUE_STRINGS = frozenset({"true", "t", "yes", "y", "1", "on"})
FALSE_STRINGS = frozenset({"false", "f", "no", "n", "0", "off"})
NULL_STRINGS = frozenset({"", "null", "none", "nil", "na", "n/a", "nan", "#n/a", "\\n"})


class DataType(str, enum.Enum):
    """Logical column types understood by every pipewright component."""

    NULL = "null"
    BOOL = "bool"
    INT = "int"
    FLOAT = "float"
    DECIMAL = "decimal"
    STRING = "string"
    DATE = "date"
    DATETIME = "datetime"
    TIME = "time"
    DURATION = "duration"
    BYTES = "bytes"
    LIST = "list"
    MAP = "map"
    ANY = "any"

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.value

    @property
    def is_numeric(self) -> bool:
        return self in NUMERIC_TYPES

    @property
    def is_temporal(self) -> bool:
        return self in TEMPORAL_TYPES

    @property
    def is_nested(self) -> bool:
        return self in (DataType.LIST, DataType.MAP)

    @property
    def python_type(self) -> type | None:
        return _PYTHON_TYPES.get(self)

    @classmethod
    def parse(cls, name: "str | DataType") -> "DataType":
        """Resolve a type name, accepting common aliases (``integer``, ``text``...)."""
        if isinstance(name, DataType):
            return name
        key = str(name).strip().lower()
        if key in _ALIASES:
            return _ALIASES[key]
        try:
            return cls(key)
        except ValueError:
            raise TypeCoercionError(name, "DataType", "unknown type name") from None

    def coerce(self, value: Any, *, strict: bool = False) -> Any:
        """Convert ``value`` to this type; see :func:`coerce`."""
        return coerce(value, self, strict=strict)


NUMERIC_TYPES = frozenset({DataType.INT, DataType.FLOAT, DataType.DECIMAL})
TEMPORAL_TYPES = frozenset({DataType.DATE, DataType.DATETIME, DataType.TIME, DataType.DURATION})

_PYTHON_TYPES: dict[DataType, type] = {
    DataType.BOOL: bool,
    DataType.INT: int,
    DataType.FLOAT: float,
    DataType.DECIMAL: decimal.Decimal,
    DataType.STRING: str,
    DataType.DATE: _dt.date,
    DataType.DATETIME: _dt.datetime,
    DataType.TIME: _dt.time,
    DataType.DURATION: _dt.timedelta,
    DataType.BYTES: bytes,
    DataType.LIST: list,
    DataType.MAP: dict,
}

_ALIASES: dict[str, DataType] = {
    "boolean": DataType.BOOL,
    "integer": DataType.INT,
    "int64": DataType.INT,
    "int32": DataType.INT,
    "bigint": DataType.INT,
    "smallint": DataType.INT,
    "long": DataType.INT,
    "double": DataType.FLOAT,
    "real": DataType.FLOAT,
    "float64": DataType.FLOAT,
    "number": DataType.FLOAT,
    "numeric": DataType.DECIMAL,
    "money": DataType.DECIMAL,
    "str": DataType.STRING,
    "text": DataType.STRING,
    "varchar": DataType.STRING,
    "char": DataType.STRING,
    "timestamp": DataType.DATETIME,
    "interval": DataType.DURATION,
    "timedelta": DataType.DURATION,
    "blob": DataType.BYTES,
    "binary": DataType.BYTES,
    "array": DataType.LIST,
    "dict": DataType.MAP,
    "object": DataType.MAP,
    "struct": DataType.MAP,
    "json": DataType.ANY,
    "variant": DataType.ANY,
}


# ---------------------------------------------------------------------------
# Null handling
# ---------------------------------------------------------------------------


def is_null(value: Any) -> bool:
    """True for ``None`` and float NaN."""
    if value is None:
        return True
    return isinstance(value, float) and math.isnan(value)
