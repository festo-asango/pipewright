"""Runtime value semantics of the SQL engine.

Implements three-valued logic (``None`` is UNKNOWN), comparisons that align
mixed operand types (numbers or dates written as strings), arithmetic with
truncating integer division, NULL on division by zero and date arithmetic,
``CAST``, ``LIKE`` matching and sorting with ``NULLS FIRST``/``LAST``.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import functools
import math
import re
from typing import Any, Callable, Sequence

from ..core.errors import QueryError, TypeCoercionError
from ..core.types import (
    DataType,
    FALSE_STRINGS,
    TRUE_STRINGS,
    coerce,
    compare_values,
    is_null,
    parse_date,
    parse_datetime,
    parse_duration,
    parse_time,
    type_of,
)


_NUMBER = (int, float, decimal.Decimal)


def _type_name(value: Any) -> str:
    return type_of(value).value


def truth(value: Any) -> bool | None:
    """Interpret ``value`` as a SQL boolean (``None`` meaning UNKNOWN)."""
    if value is None or value is True or value is False:
        return value
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, _NUMBER):
        return value != 0
    if isinstance(value, str):
        key = value.strip().lower()
        if key in TRUE_STRINGS:
            return True
        if key in FALSE_STRINGS:
            return False
    raise QueryError(f"expected a boolean value, got {_type_name(value)} {value!r}")


def logical_not(value: Any) -> bool | None:
    result = truth(value)
    return None if result is None else not result


def logical_and(left: Any, right: Any) -> bool | None:
    a, b = truth(left), truth(right)
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def _parse_number(text: str) -> int | float | None:
    stripped = text.strip()
    try:
        return int(stripped)
    except ValueError:
        pass
    try:
        return float(stripped)
    except ValueError:
        return None


def _align(a: Any, b: Any) -> tuple[Any, Any]:
    """Convert mixed operand types to a common comparable representation."""
    if type(a) is type(b):
        return a, b
    if isinstance(a, str) and not isinstance(b, str):
        b2, a2 = _align(b, a)
        return a2, b2
    if isinstance(a, decimal.Decimal) and isinstance(b, float):
        return float(a), b
    if isinstance(a, float) and isinstance(b, decimal.Decimal):
        return a, float(b)
    if isinstance(b, str):
        try:
            if isinstance(a, bool):
                key = b.strip().lower()
                if key in TRUE_STRINGS or key in FALSE_STRINGS:
                    return a, key in TRUE_STRINGS
            elif isinstance(a, _NUMBER):
                number = _parse_number(b)
                if number is not None:
                    return (float(a), number) if isinstance(a, decimal.Decimal) and isinstance(number, float) else (a, number)
            elif isinstance(a, _dt.datetime):
                return a, parse_datetime(b)
            elif isinstance(a, _dt.date):
                return a, parse_date(b)
            elif isinstance(a, _dt.time):
                return a, parse_time(b)
            elif isinstance(a, _dt.timedelta):
                return a, parse_duration(b)
        except TypeCoercionError:
            return a, b
        return a, b
    if isinstance(a, _dt.datetime) and isinstance(b, _dt.date) and not isinstance(b, _dt.datetime):
        return a, _dt.datetime(b.year, b.month, b.day, tzinfo=a.tzinfo)
    if isinstance(b, _dt.datetime) and isinstance(a, _dt.date) and not isinstance(a, _dt.datetime):
        return _dt.datetime(a.year, a.month, a.day, tzinfo=b.tzinfo), b
    return a, b


def compare(left: Any, right: Any) -> int | None:
    """Three-way comparison; ``None`` when either side is NULL."""
    if is_null(left) or is_null(right):
        return None
    a, b = _align(left, right)
    try:
        return (a > b) - (a < b)
    except TypeError:
        raise QueryError(f"cannot compare {_type_name(left)} {left!r} with {_type_name(right)} {right!r}") from None


def equals(left: Any, right: Any) -> bool | None:
    """SQL ``=``: ``None`` when either side is NULL, never raises."""
    if is_null(left) or is_null(right):
        return None
    a, b = _align(left, right)
    try:
        return bool(a == b)
    except TypeError:
        return False


_COMPARATORS: dict[str, Callable[[int], bool]] = {
    "<": lambda c: c < 0,
    "<=": lambda c: c <= 0,
    ">": lambda c: c > 0,
    ">=": lambda c: c >= 0,
}
