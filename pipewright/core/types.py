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


def is_null_string(value: str) -> bool:
    return value.strip().lower() in NULL_STRINGS


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$")
_DURATION_RE = re.compile(
    r"^(?:(?P<days>-?\d+(?:\.\d+)?)d)?\s*(?:(?P<hours>-?\d+(?:\.\d+)?)h)?\s*"
    r"(?:(?P<minutes>-?\d+(?:\.\d+)?)m)?\s*(?:(?P<seconds>-?\d+(?:\.\d+)?)s)?$"
)
_CLOCK_DURATION_RE = re.compile(r"^(?P<sign>-)?(?:(?P<days>\d+) days?, )?(?P<h>\d+):(?P<m>\d{2}):(?P<s>\d{2}(?:\.\d+)?)$")

DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d.%m.%Y", "%m/%d/%Y", "%d %b %Y", "%b %d, %Y", "%Y%m%d")
DATETIME_FORMATS = (
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%d.%m.%Y %H:%M:%S",
)
TIME_FORMATS = ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M:%S %p")


def parse_bool(text: str) -> bool:
    key = text.strip().lower()
    if key in TRUE_STRINGS:
        return True
    if key in FALSE_STRINGS:
        return False
    raise TypeCoercionError(text, "bool")


def parse_int(text: str) -> int:
    stripped = text.strip().replace("_", "")
    if _INT_RE.match(stripped):
        return int(stripped)
    if _THOUSANDS_RE.match(stripped) and "." not in stripped:
        return int(stripped.replace(",", ""))
    if _FLOAT_RE.match(stripped):
        as_float = float(stripped)
        if as_float.is_integer():
            return int(as_float)
    raise TypeCoercionError(text, "int")


def parse_float(text: str) -> float:
    stripped = text.strip().replace("_", "")
    lowered = stripped.lower()
    if lowered in ("inf", "+inf", "infinity"):
        return math.inf
    if lowered in ("-inf", "-infinity"):
        return -math.inf
    if stripped.endswith("%"):
        return parse_float(stripped[:-1]) / 100.0
    if _FLOAT_RE.match(stripped):
        return float(stripped)
    if _THOUSANDS_RE.match(stripped):
        return float(stripped.replace(",", ""))
    raise TypeCoercionError(text, "float")


def parse_decimal(text: str) -> decimal.Decimal:
    stripped = text.strip().replace("_", "")
    for symbol in ("$", "€", "£", "¥"):
        stripped = stripped.replace(symbol, "")
    if _THOUSANDS_RE.match(stripped):
        stripped = stripped.replace(",", "")
    try:
        result = decimal.Decimal(stripped)
    except decimal.InvalidOperation:
        raise TypeCoercionError(text, "decimal") from None
    if not result.is_finite():
        raise TypeCoercionError(text, "decimal", "non-finite value")
    return result


def parse_date(text: str, formats: Iterable[str] = DATE_FORMATS) -> _dt.date:
    stripped = text.strip()
    try:
        return _dt.date.fromisoformat(stripped)
    except ValueError:
        pass
    for fmt in formats:
        try:
            return _dt.datetime.strptime(stripped, fmt).date()
        except ValueError:
            continue
    # Accept full timestamps by truncating them.
    try:
        return parse_datetime(stripped).date()
    except TypeCoercionError:
        raise TypeCoercionError(text, "date") from None


def parse_datetime(text: str, formats: Iterable[str] = DATETIME_FORMATS) -> _dt.datetime:
    stripped = text.strip()
    candidate = stripped[:-1] + "+00:00" if stripped.endswith("Z") else stripped
    try:
        return _dt.datetime.fromisoformat(candidate)
    except ValueError:
        pass
    for fmt in formats:
        try:
            return _dt.datetime.strptime(stripped, fmt)
        except ValueError:
            continue
    if _INT_RE.match(stripped):
        # Unix epoch seconds or milliseconds.
        seconds = int(stripped)
        if abs(seconds) > 10**11:
            seconds //= 1000
        return _dt.datetime.fromtimestamp(seconds, tz=_dt.timezone.utc)
    raise TypeCoercionError(text, "datetime")


def parse_time(text: str) -> _dt.time:
    stripped = text.strip()
    try:
        return _dt.time.fromisoformat(stripped)
    except ValueError:
        pass
    for fmt in TIME_FORMATS:
        try:
            return _dt.datetime.strptime(stripped.upper(), fmt).time()
        except ValueError:
            continue
    raise TypeCoercionError(text, "time")


def parse_duration(text: str) -> _dt.timedelta:
    """Parse ``1d 2h 30m``, ``90s``, ``1:30:00``, ISO-8601 ``PT1H30M`` or seconds."""
    stripped = text.strip()
    if not stripped:
        raise TypeCoercionError(text, "duration")
    iso = _parse_iso_duration(stripped)
    if iso is not None:
        return iso
    clock = _CLOCK_DURATION_RE.match(stripped)
    if clock:
        delta = _dt.timedelta(
            days=int(clock.group("days") or 0),
            hours=int(clock.group("h")),
            minutes=int(clock.group("m")),
            seconds=float(clock.group("s")),
        )
        return -delta if clock.group("sign") else delta
    if _FLOAT_RE.match(stripped):
        return _dt.timedelta(seconds=float(stripped))
    match = _DURATION_RE.match(stripped.replace(" ", ""))
    if match and any(match.groupdict().values()):
        parts = {k: float(v) for k, v in match.groupdict().items() if v}
        return _dt.timedelta(**parts)
    raise TypeCoercionError(text, "duration")


_ISO_DURATION_RE = re.compile(
    r"^(?P<sign>-)?P(?:(?P<weeks>\d+(?:\.\d+)?)W)?(?:(?P<days>\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(?P<hours>\d+(?:\.\d+)?)H)?(?:(?P<minutes>\d+(?:\.\d+)?)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$"
)


def _parse_iso_duration(text: str) -> _dt.timedelta | None:
    match = _ISO_DURATION_RE.match(text.upper())
    if not match or text.upper() in ("P", "PT", "-P"):
        return None
    parts = {k: float(v) for k, v in match.groupdict().items() if v and k != "sign"}
    delta = _dt.timedelta(**parts)
    return -delta if match.group("sign") else delta


def format_duration(delta: _dt.timedelta) -> str:
    """Compact human form, e.g. ``1d 2h 3m 4s`` or ``250ms``."""
    total = delta.total_seconds()
    sign = "-" if total < 0 else ""
    total = abs(total)
    if total < 1:
        return f"{sign}{total * 1000:.0f}ms"
    days, rem = divmod(int(total), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    fraction = total - int(total)
    if seconds or fraction or not parts:
        parts.append(f"{seconds + fraction:.3g}s" if fraction else f"{seconds}s")
    return sign + " ".join(parts)


# ---------------------------------------------------------------------------
# Coercion
# ---------------------------------------------------------------------------


def coerce(value: Any, dtype: DataType | str, *, strict: bool = False) -> Any:
    """Convert ``value`` to the canonical Python representation of ``dtype``.

    ``None``, NaN and (for non-string targets) null-like strings become
    ``None``.  With ``strict=True`` lossy conversions such as ``1.5 -> INT``
    raise :class:`TypeCoercionError` instead of truncating.
    """
    dtype = DataType.parse(dtype)
    if is_null(value):
        return None
    if dtype is DataType.ANY:
        return value
    if dtype is DataType.NULL:
        if isinstance(value, str) and is_null_string(value):
            return None
        raise TypeCoercionError(value, "null")
    if isinstance(value, str) and dtype is not DataType.STRING and is_null_string(value):
        return None
    converter = _COERCERS[dtype]
    try:
        return converter(value, strict)
    except TypeCoercionError:
        raise
    except (ValueError, TypeError, OverflowError, decimal.InvalidOperation) as exc:
        raise TypeCoercionError(value, dtype.value, str(exc)) from None


def _to_bool(value: Any, strict: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, decimal.Decimal)):
        if strict and value not in (0, 1):
            raise TypeCoercionError(value, "bool", "only 0 and 1 convert in strict mode")
        return bool(value)
    if isinstance(value, str):
        return parse_bool(value)
    raise TypeCoercionError(value, "bool")


def _to_int(value: Any, strict: bool) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, (float, decimal.Decimal)):
        if isinstance(value, float) and math.isinf(value):
            raise TypeCoercionError(value, "int", "infinite")
        if strict and value != int(value):
            raise TypeCoercionError(value, "int", "fractional part would be lost")
        return int(value)
    if isinstance(value, str):
        if strict:
            return parse_int(value)
        try:
            return parse_int(value)
        except TypeCoercionError:
            pass
        try:
            return int(parse_float(value))
        except (TypeCoercionError, OverflowError):
            raise TypeCoercionError(value, "int") from None
    if isinstance(value, _dt.timedelta):
        return int(value.total_seconds())
    raise TypeCoercionError(value, "int")


def _to_float(value: Any, strict: bool) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float, decimal.Decimal)):
        return float(value)
    if isinstance(value, str):
        return parse_float(value)
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    raise TypeCoercionError(value, "float")


def _to_decimal(value: Any, strict: bool) -> decimal.Decimal:
    if isinstance(value, decimal.Decimal):
        return value
    if isinstance(value, bool):
        return decimal.Decimal(int(value))
    if isinstance(value, int):
        return decimal.Decimal(value)
    if isinstance(value, float):
        if math.isinf(value):
            raise TypeCoercionError(value, "decimal", "infinite")
        return decimal.Decimal(repr(value))
    if isinstance(value, str):
        return parse_decimal(value)
    raise TypeCoercionError(value, "decimal")


def _to_string(value: Any, strict: bool) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return format_duration(value)
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return base64.b64encode(value).decode("ascii")
    if isinstance(value, (list, dict)):
        return json.dumps(value, default=str, sort_keys=True)
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e16:
        return repr(value)
    return str(value)


def _to_date(value: Any, strict: bool) -> _dt.date:
    if isinstance(value, _dt.datetime):
        if strict and value.time() != _dt.time():
            raise TypeCoercionError(value, "date", "time component would be lost")
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, str):
        return parse_date(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _dt.datetime.fromtimestamp(value, tz=_dt.timezone.utc).date()
    raise TypeCoercionError(value, "date")


def _to_datetime(value: Any, strict: bool) -> _dt.datetime:
    if isinstance(value, _dt.datetime):
        return value
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day)
    if isinstance(value, str):
        return parse_datetime(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _dt.datetime.fromtimestamp(value, tz=_dt.timezone.utc)
    raise TypeCoercionError(value, "datetime")


def _to_time(value: Any, strict: bool) -> _dt.time:
    if isinstance(value, _dt.datetime):
        return value.timetz() if value.tzinfo else value.time()
    if isinstance(value, _dt.time):
        return value
    if isinstance(value, str):
        return parse_time(value)
    raise TypeCoercionError(value, "time")


def _to_duration(value: Any, strict: bool) -> _dt.timedelta:
    if isinstance(value, _dt.timedelta):
        return value
    if isinstance(value, bool):
        raise TypeCoercionError(value, "duration")
    if isinstance(value, (int, float, decimal.Decimal)):
        return _dt.timedelta(seconds=float(value))
    if isinstance(value, str):
        return parse_duration(value)
    raise TypeCoercionError(value, "duration")


def _to_bytes(value: Any, strict: bool) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        if value.startswith("base64:"):
            return base64.b64decode(value[7:])
        if value.startswith("0x") and len(value) % 2 == 0:
            try:
                return bytes.fromhex(value[2:])
            except ValueError:
                pass
        return value.encode("utf-8")
    raise TypeCoercionError(value, "bytes")


def _to_list(value: Any, strict: bool) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set, frozenset)):
        return list(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            decoded = json.loads(stripped)
            if isinstance(decoded, list):
                return decoded
        if strict:
            raise TypeCoercionError(value, "list", "expected a JSON array")
        return [part.strip() for part in stripped.split(",")] if stripped else []
    if strict:
        raise TypeCoercionError(value, "list")
    return [value]


def _to_map(value: Any, strict: bool) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        decoded = json.loads(value)
        if isinstance(decoded, dict):
            return decoded
        raise TypeCoercionError(value, "map", "expected a JSON object")
    if isinstance(value, (list, tuple)) and all(isinstance(p, (list, tuple)) and len(p) == 2 for p in value):
        return {k: v for k, v in value}
    raise TypeCoercionError(value, "map")


_COERCERS: dict[DataType, Callable[[Any, bool], Any]] = {
    DataType.BOOL: _to_bool,
    DataType.INT: _to_int,
    DataType.FLOAT: _to_float,
    DataType.DECIMAL: _to_decimal,
    DataType.STRING: _to_string,
    DataType.DATE: _to_date,
    DataType.DATETIME: _to_datetime,
    DataType.TIME: _to_time,
    DataType.DURATION: _to_duration,
    DataType.BYTES: _to_bytes,
    DataType.LIST: _to_list,
    DataType.MAP: _to_map,
}


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------


def type_of(value: Any) -> DataType:
    """Logical type of an already-typed Python value (no string parsing)."""
    if is_null(value):
        return DataType.NULL
    if isinstance(value, bool):
        return DataType.BOOL
    if isinstance(value, int):
        return DataType.INT
    if isinstance(value, float):
        return DataType.FLOAT
    if isinstance(value, decimal.Decimal):
        return DataType.DECIMAL
    if isinstance(value, str):
        return DataType.STRING
    if isinstance(value, _dt.datetime):
        return DataType.DATETIME
    if isinstance(value, _dt.date):
        return DataType.DATE
    if isinstance(value, _dt.time):
        return DataType.TIME
    if isinstance(value, _dt.timedelta):
        return DataType.DURATION
    if isinstance(value, (bytes, bytearray)):
        return DataType.BYTES
    if isinstance(value, (list, tuple, set, frozenset)):
        return DataType.LIST
    if isinstance(value, dict):
        return DataType.MAP
    return DataType.ANY


# Order matters: the first type whose parser accepts the text wins.
_STRING_INFERENCE_ORDER: tuple[tuple[DataType, Callable[[str], Any]], ...] = (
    (DataType.INT, lambda s: _INT_RE.match(s.strip()) and int(s)),
    (DataType.FLOAT, lambda s: _FLOAT_RE.match(s.strip()) and float(s)),
    (DataType.BOOL, parse_bool),
    (DataType.DATE, lambda s: _dt.date.fromisoformat(s.strip())),
    (DataType.DATETIME, lambda s: _dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))),
    (DataType.TIME, lambda s: _dt.time.fromisoformat(s.strip())),
)


def infer_string_type(text: str) -> DataType:
    """Guess the most specific logical type for a raw string."""
    if is_null_string(text):
        return DataType.NULL
    for dtype, parser in _STRING_INFERENCE_ORDER:
        try:
            result = parser(text)
        except (ValueError, TypeError, TypeCoercionError):
            continue
        if result is None or result is False and dtype in (DataType.INT, DataType.FLOAT):
            continue
        return dtype
    return DataType.STRING


def infer_type(values: Iterable[Any], *, parse_strings: bool = False) -> DataType:
    """Infer the narrowest type able to represent every non-null value."""
    result = DataType.NULL
    for value in values:
        if isinstance(value, str) and parse_strings:
            dtype = infer_string_type(value)
        else:
            dtype = type_of(value)
        result = common_supertype(result, dtype)
        if result in (DataType.STRING, DataType.ANY) and not parse_strings:
            break
    return result


_NUMERIC_RANK = {DataType.BOOL: 0, DataType.INT: 1, DataType.DECIMAL: 2, DataType.FLOAT: 3}


def common_supertype(a: DataType, b: DataType) -> DataType:
    """Smallest type both ``a`` and ``b`` can be widened to."""
    if a is b:
        return a
    if a is DataType.NULL:
        return b
    if b is DataType.NULL:
        return a
    if DataType.ANY in (a, b):
        return DataType.ANY
    if a in _NUMERIC_RANK and b in _NUMERIC_RANK:
        if DataType.BOOL in (a, b):
            # bool mixed with numbers widens to the numeric type.
            return b if a is DataType.BOOL else a
        if {a, b} == {DataType.DECIMAL, DataType.FLOAT}:
            return DataType.FLOAT
        return a if _NUMERIC_RANK[a] > _NUMERIC_RANK[b] else b
    if {a, b} == {DataType.DATE, DataType.DATETIME}:
        return DataType.DATETIME
    return DataType.STRING if DataType.LIST not in (a, b) and DataType.MAP not in (a, b) else DataType.ANY


def can_cast(source: DataType, target: DataType) -> bool:
    """Whether :func:`coerce` can in principle convert ``source`` to ``target``."""
    if source is target or target in (DataType.ANY, DataType.STRING) or source is DataType.NULL:
        return True
    if source is DataType.STRING:
        return target is not DataType.NULL
    if source in _NUMERIC_RANK and target in _NUMERIC_RANK:
        return True
    if source is DataType.DURATION and target in (DataType.INT, DataType.FLOAT):
        return True
    if source.is_numeric and target is DataType.DURATION:
        return True
    if source in (DataType.DATE, DataType.DATETIME) and target in (DataType.DATE, DataType.DATETIME):
        return True
    if source is DataType.DATETIME and target is DataType.TIME:
        return True
    if source.is_numeric and target in (DataType.DATE, DataType.DATETIME):
        return True
    return False


def compare_values(a: Any, b: Any) -> int:
    """Total ordering used for sorting heterogeneous columns.

    Nulls sort first; values of incomparable types are ordered by type name so
    that sorting never raises.
    """
    a_null, b_null = is_null(a), is_null(b)
    if a_null or b_null:
        return (not a_null) - (not b_null)
    try:
        if a < b:
            return -1
        if a > b:
            return 1
        return 0
    except TypeError:
        ta, tb = type_of(a).value, type_of(b).value
        if ta != tb:
            return -1 if ta < tb else 1
        sa, sb = str(a), str(b)
        return (sa > sb) - (sa < sb)


class SortKey:
    """Wrapper giving any value the ordering of :func:`compare_values`."""

    __slots__ = ("value", "descending")

    def __init__(self, value: Any, descending: bool = False) -> None:
        self.value = value
        self.descending = descending

    def __lt__(self, other: "SortKey") -> bool:
        result = compare_values(self.value, other.value)
        return result > 0 if self.descending else result < 0

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SortKey) and compare_values(self.value, other.value) == 0

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"SortKey({self.value!r}, descending={self.descending})"
