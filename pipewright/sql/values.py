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


def comparison(op: str) -> Callable[[Any, Any], bool | None]:
    """Return a NULL-propagating implementation of comparison operator ``op``."""
    if op == "=":
        return equals
    if op == "<>":
        def not_equal(a: Any, b: Any) -> bool | None:
            result = equals(a, b)
            return None if result is None else not result
        return not_equal
    test = _COMPARATORS[op]

    def ordered(a: Any, b: Any) -> bool | None:
        result = compare(a, b)
        return None if result is None else test(result)

    return ordered


def _as_datetime(value: _dt.date) -> _dt.datetime:
    if isinstance(value, _dt.datetime):
        return value
    return _dt.datetime(value.year, value.month, value.day)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _date_arithmetic(op: str, a: Any, b: Any) -> Any:
    """Arithmetic involving dates, datetimes and intervals, or ``NotImplemented``."""
    is_date = lambda v: isinstance(v, _dt.date)  # noqa: E731
    if op == "+":
        if is_date(a) and _is_int(b):
            return a + _dt.timedelta(days=b)
        if _is_int(a) and is_date(b):
            return b + _dt.timedelta(days=a)
        if is_date(b) and isinstance(a, _dt.timedelta):
            a, b = b, a
        if is_date(a) and isinstance(b, _dt.timedelta):
            if not isinstance(a, _dt.datetime) and b % _dt.timedelta(days=1):
                return _as_datetime(a) + b
            return a + b
    if op == "-":
        if is_date(a) and _is_int(b):
            return a - _dt.timedelta(days=b)
        if is_date(a) and is_date(b):
            if not isinstance(a, _dt.datetime) and not isinstance(b, _dt.datetime):
                return (a - b).days
            return _as_datetime(a) - _as_datetime(b)
        if is_date(a) and isinstance(b, _dt.timedelta):
            if not isinstance(a, _dt.datetime) and b % _dt.timedelta(days=1):
                return _as_datetime(a) - b
            return a - b
    if op == "*":
        if isinstance(a, _dt.timedelta) and isinstance(b, _NUMBER):
            return a * float(b) if isinstance(b, decimal.Decimal) else a * b
        if isinstance(b, _dt.timedelta) and isinstance(a, _NUMBER):
            return b * float(a) if isinstance(a, decimal.Decimal) else b * a
    return NotImplemented


def divide(a: Any, b: Any) -> Any:
    """SQL division: integer operands truncate toward zero, ``x / 0`` is NULL."""
    if is_null(a) or is_null(b):
        return None
    if isinstance(b, _NUMBER) and b == 0:
        return None
    if _is_int(a) and _is_int(b):
        quotient = abs(a) // abs(b)
        return quotient if (a >= 0) == (b > 0) else -quotient
    if isinstance(a, _dt.timedelta):
        if isinstance(b, _dt.timedelta):
            return None if not b else a / b
        if isinstance(b, _NUMBER):
            return a / float(b)
    a, b = _numeric_pair(a, b)
    return a / b


def modulo(a: Any, b: Any) -> Any:
    """SQL remainder; the result takes the sign of the dividend."""
    if is_null(a) or is_null(b):
        return None
    if isinstance(b, _NUMBER) and b == 0:
        return None
    if _is_int(a) and _is_int(b):
        remainder = abs(a) % abs(b)
        return remainder if a >= 0 else -remainder
    a, b = _numeric_pair(a, b)
    if isinstance(a, float) or isinstance(b, float):
        return math.fmod(a, b)
    return a % b


def _numeric_pair(a: Any, b: Any) -> tuple[Any, Any]:
    if not isinstance(a, _NUMBER) or not isinstance(b, _NUMBER):
        raise QueryError(f"cannot divide {_type_name(a)} {a!r} by {_type_name(b)} {b!r}")
    if isinstance(a, decimal.Decimal) and isinstance(b, float):
        return float(a), b
    if isinstance(a, float) and isinstance(b, decimal.Decimal):
        return a, float(b)
    return a, b


_PYTHON_OPS: dict[str, Callable[[Any, Any], Any]] = {
    "+": lambda a, b: a + b,
    "-": lambda a, b: a - b,
    "*": lambda a, b: a * b,
}


def arithmetic(op: str, a: Any, b: Any) -> Any:
    """Apply ``+ - * / %`` with SQL NULL semantics."""
    if op == "/":
        return divide(a, b)
    if op == "%":
        return modulo(a, b)
    if is_null(a) or is_null(b):
        return None
    if isinstance(a, (_dt.date, _dt.timedelta)) or isinstance(b, (_dt.date, _dt.timedelta)):
        result = _date_arithmetic(op, a, b)
        if result is not NotImplemented:
            return result
    if isinstance(a, str) or isinstance(b, str) or not isinstance(a, _NUMBER) and not isinstance(a, _dt.timedelta):
        raise QueryError(f"operator {op} cannot be applied to {_type_name(a)} and {_type_name(b)}")
    if isinstance(a, decimal.Decimal) and isinstance(b, float):
        a = float(a)
    elif isinstance(a, float) and isinstance(b, decimal.Decimal):
        b = float(b)
    try:
        return _PYTHON_OPS[op](a, b)
    except TypeError:
        raise QueryError(f"operator {op} cannot be applied to {_type_name(a)} and {_type_name(b)}") from None
    except OverflowError:
        raise QueryError(f"numeric overflow in {a!r} {op} {b!r}") from None


def negate(value: Any) -> Any:
    if is_null(value):
        return None
    if isinstance(value, bool) or not isinstance(value, (*_NUMBER, _dt.timedelta)):
        raise QueryError(f"cannot negate {_type_name(value)} {value!r}")
    return -value


def to_text(value: Any) -> str:
    """String form used by ``||``, ``CONCAT`` and string functions."""
    if isinstance(value, str):
        return value
    return coerce(value, DataType.STRING)


def concat(a: Any, b: Any) -> str | None:
    """The ``||`` operator: NULL if either operand is NULL."""
    if is_null(a) or is_null(b):
        return None
    return to_text(a) + to_text(b)


def _round_half_away(value: float | decimal.Decimal) -> int:
    quantized = decimal.Decimal(str(value)).quantize(decimal.Decimal(1), rounding=decimal.ROUND_HALF_UP)
    return int(quantized)


def cast_value(value: Any, dtype: DataType) -> Any:
    """Implement ``CAST(value AS dtype)``.

    Fractional numbers are rounded half away from zero when cast to an
    integer, as in PostgreSQL; failures raise :class:`QueryError`.
    """
    if is_null(value):
        return None
    if dtype is DataType.INT and isinstance(value, (float, decimal.Decimal)) and not isinstance(value, bool):
        if isinstance(value, float) and math.isinf(value):
            raise QueryError(f"cannot cast {value!r} to int")
        return _round_half_away(value)
    if dtype is DataType.INT and isinstance(value, str):
        number = _parse_number(value)
        if isinstance(number, float) and not math.isinf(number):
            return _round_half_away(number)
    try:
        return coerce(value, dtype)
    except TypeCoercionError as exc:
        raise QueryError(f"cannot cast {_type_name(value)} {value!r} to {dtype.value}: {exc.message}") from None


@functools.lru_cache(maxsize=512)
def like_regex(pattern: str, escape: str | None = "\\", case_insensitive: bool = False) -> re.Pattern[str]:
    """Translate a ``LIKE`` pattern into a compiled regular expression."""
    if escape is not None and len(escape) != 1:
        raise QueryError(f"LIKE escape must be a single character, got {escape!r}")
    parts: list[str] = []
    i = 0
    while i < len(pattern):
        char = pattern[i]
        if escape is not None and char == escape:
            if i + 1 >= len(pattern):
                raise QueryError(f"LIKE pattern {pattern!r} ends with the escape character")
            parts.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if char == "%":
            parts.append(".*")
        elif char == "_":
            parts.append(".")
        else:
            parts.append(re.escape(char))
        i += 1
    flags = re.DOTALL | (re.IGNORECASE if case_insensitive else 0)
    return re.compile("".join(parts), flags)


def like(value: Any, pattern: Any, escape: str | None = "\\", case_insensitive: bool = False) -> bool | None:
    """SQL ``LIKE``/``ILIKE``; ``%`` matches any run and ``_`` one character."""
    if is_null(value) or is_null(pattern):
        return None
    regex = like_regex(to_text(pattern), escape, case_insensitive)
    return regex.fullmatch(to_text(value)) is not None


def compare_for_sort(a: Any, b: Any, descending: bool, nulls_first: bool) -> int:
    """Compare two sort-key values honouring direction and NULL placement."""
    a_null, b_null = is_null(a), is_null(b)
    if a_null or b_null:
        if a_null and b_null:
            return 0
        return -1 if a_null == nulls_first else 1
    if type(a) is not type(b):
        a, b = _align(a, b)
    result = compare_values(a, b)
    return -result if descending else result


def sort_rows(
    rows: Sequence[Any],
    keys: Sequence[Callable[[Any], Any]],
    directions: Sequence[tuple[bool, bool]],
) -> list[Any]:
    """Stable multi-key sort.

    ``keys`` extract the sort values from a row and ``directions`` holds a
    ``(descending, nulls_first)`` pair for each key.
    """
    if not keys:
        return list(rows)
    decorated = [(tuple(key(row) for key in keys), row) for row in rows]

    def cmp(x: tuple[tuple[Any, ...], Any], y: tuple[tuple[Any, ...], Any]) -> int:
        for i, (descending, nulls_first) in enumerate(directions):
            result = compare_for_sort(x[0][i], y[0][i], descending, nulls_first)
            if result:
                return result
        return 0

    decorated.sort(key=functools.cmp_to_key(cmp))
    return [row for _, row in decorated]
