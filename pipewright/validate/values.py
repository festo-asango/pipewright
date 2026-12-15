"""Value helpers shared by validation rules, profiling and drift detection.

Rules see plain Python values straight from :class:`~pipewright.core.table.Table`
rows.  The helpers here normalise the handful of conversions every rule needs:
numbers for statistics, durations and timestamps for freshness checks, column
lists from ``column`` / ``columns`` options, and JSON-friendly renderings of
arbitrary values for reports.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import math
from typing import Any, Iterable, Mapping, Sequence

from ..core.errors import ConfigError, TypeCoercionError
from ..core.table import hashable
from ..core.types import is_null, parse_datetime, parse_duration

UTC = _dt.timezone.utc


def as_float(value: Any) -> float | None:
    """Return ``value`` as a float, or ``None`` for nulls and non-numbers.

    Booleans are deliberately not treated as numbers so that a ``True`` in a
    numeric column is reported rather than silently counted as ``1``.
    """
    if is_null(value) or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, decimal.Decimal)):
        result = float(value)
        return None if math.isnan(result) else result
    return None


def numeric_values(values: Iterable[Any]) -> list[float]:
    """Finite and infinite numeric values of ``values`` as floats, skipping the rest."""
    out: list[float] = []
    for value in values:
        number = as_float(value)
        if number is not None:
            out.append(number)
    return out


def finite_values(values: Iterable[Any]) -> list[float]:
    """Like :func:`numeric_values` but also drops infinities."""
    return [v for v in numeric_values(values) if math.isfinite(v)]


def is_blank(value: Any) -> bool:
    """True for nulls and strings containing only whitespace."""
    if is_null(value):
        return True
    return isinstance(value, str) and not value.strip()


def parse_duration_option(value: Any, option: str) -> _dt.timedelta:
    """Interpret a configuration value as a duration.

    Accepts :class:`datetime.timedelta`, a number of seconds, or any string
    understood by :func:`pipewright.core.types.parse_duration` (``"1d 2h"``,
    ``"PT30M"``, ``"90s"``...).
    """
    if isinstance(value, _dt.timedelta):
        return value
    if isinstance(value, bool):
        raise ConfigError(f"option {option!r} must be a duration, got a boolean", details={"option": option})
    if isinstance(value, (int, float, decimal.Decimal)):
        return _dt.timedelta(seconds=float(value))
    if isinstance(value, str):
        try:
            return parse_duration(value)
        except TypeCoercionError:
            raise ConfigError(
                f"option {option!r} is not a valid duration: {value!r}",
                details={"option": option, "value": value},
            ) from None
    raise ConfigError(
        f"option {option!r} must be a duration, got {type(value).__name__}",
        details={"option": option},
    )


def to_datetime(value: Any, *, default_tz: _dt.tzinfo = UTC) -> _dt.datetime | None:
    """Convert timestamps, dates, ISO strings and epoch numbers to aware datetimes.

    Naive values are assumed to be in ``default_tz``.  Returns ``None`` for
    nulls; raises :class:`TypeCoercionError` for values that are not
    timestamps.
    """
    if is_null(value):
        return None
    if isinstance(value, _dt.datetime):
        result = value
    elif isinstance(value, _dt.date):
        result = _dt.datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        result = parse_datetime(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
        if abs(seconds) > 1e11:
            seconds /= 1000.0
        result = _dt.datetime.fromtimestamp(seconds, tz=UTC)
    else:
        raise TypeCoercionError(value, "datetime")
    if result.tzinfo is None:
        result = result.replace(tzinfo=default_tz)
    return result


def resolve_columns(column: str | None, columns: str | Sequence[str] | None, *, rule: str, required: bool = True) -> tuple[str, ...]:
    """Merge the ``column`` and ``columns`` options of a rule into a tuple.

    Both spellings are accepted so that configs read naturally for single-
    and multi-column rules.  Duplicate names are removed, order is kept.
    """
    names: list[str] = []
    if column is not None:
        if not isinstance(column, str) or not column:
            raise ConfigError(f"{rule}: 'column' must be a non-empty string", details={"rule": rule})
        names.append(column)
    if columns is not None:
        if isinstance(columns, str):
            names.extend(part.strip() for part in columns.split(",") if part.strip())
        else:
            for name in columns:
                if not isinstance(name, str) or not name:
                    raise ConfigError(f"{rule}: column names must be non-empty strings", details={"rule": rule})
                names.append(name)
    unique = tuple(dict.fromkeys(names))
    if required and not unique:
        raise ConfigError(f"{rule} requires 'column' or 'columns'", details={"rule": rule})
    return unique


def row_key(row: Mapping[str, Any], columns: Sequence[str], *, fold_case: bool = False) -> tuple[Any, ...]:
    """Hashable tuple of ``row``'s values for ``columns``."""
    values = []
    for name in columns:
        value = row[name]
        if fold_case and isinstance(value, str):
            value = value.casefold()
        values.append(hashable(value))
    return tuple(values)


def key_has_null(key: tuple[Any, ...]) -> bool:
    return any(is_null(part) for part in key)


def display_key(row: Mapping[str, Any], columns: Sequence[str]) -> Any:
    """Single value for one column, a tuple of values for several."""
    if len(columns) == 1:
        return row[columns[0]]
    return tuple(row[name] for name in columns)


def ratio(part: float, whole: float) -> float:
    """``part / whole``, defined as ``1.0`` when ``whole`` is zero."""
    return part / whole if whole else 1.0


def check_ratio_option(value: Any, option: str, rule: str) -> float | None:
    """Validate an optional ratio option lies in ``[0, 1]``."""
    if value is None:
        return None
    number = as_float(value)
    if number is None or not 0.0 <= number <= 1.0:
        raise ConfigError(
            f"{rule}: option {option!r} must be a number between 0 and 1, got {value!r}",
            details={"rule": rule, "option": option},
        )
    return number


def check_number_option(value: Any, option: str, rule: str) -> float | None:
    """Validate an optional numeric option."""
    if value is None:
        return None
    number = as_float(value)
    if number is None:
        raise ConfigError(f"{rule}: option {option!r} must be a number, got {value!r}", details={"rule": rule, "option": option})
    return number


def format_value(value: Any, max_length: int = 60) -> str:
    """Short human-readable rendering used in messages and text reports."""
    if value is None:
        return "null"
    if isinstance(value, float) and math.isnan(value):
        return "NaN"
    if isinstance(value, str):
        text = repr(value)
    elif isinstance(value, (_dt.date, _dt.time)):
        text = value.isoformat()
    elif isinstance(value, _dt.timedelta):
        text = str(value)
    elif isinstance(value, float):
        text = f"{value:.6g}"
    else:
        text = repr(value) if isinstance(value, (bytes, tuple, list, dict)) else str(value)
    if len(text) > max_length:
        text = text[: max_length - 3] + "..."
    return text


def jsonable(value: Any) -> Any:
    """Convert ``value`` into something :func:`json.dumps` accepts losslessly enough."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return value
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, Mapping):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in value]
    if hasattr(value, "to_dict"):
        return jsonable(value.to_dict())
    if hasattr(value, "value") and isinstance(getattr(value, "value"), str):
        return value.value
    return repr(value)
