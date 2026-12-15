"""Runtime semantics shared by the tree-walking evaluator and the compiler.

Both execution strategies call the functions in this module, which is what
guarantees that they produce identical results.  The rules follow SQL:

* any arithmetic or comparison with ``null`` yields ``null``;
* division and modulo by zero yield ``null``;
* ``and`` / ``or`` / ``not`` use three-valued logic, where non-boolean values
  are converted with Python truthiness;
* comparing a temporal value with a string parses the string, so
  ``order_date >= '2024-01-01'`` works on ``date`` columns;
* operations on incompatible types raise :class:`ExpressionError`.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import functools
import json
import operator
import re
from typing import Any, Callable, Iterable, Mapping

from ..core.errors import ExpressionError, TypeCoercionError
from ..core.types import DataType, coerce, parse_date, parse_datetime, parse_time, type_of
from .diagnostics import did_you_mean
from .literals import parse_interval


def type_name(value: Any) -> str:
    """Logical type name of a runtime value, for error messages."""
    return type_of(value).value


# -- three-valued logic ----------------------------------------------------------


def truth(value: Any) -> bool | None:
    """Convert a value to ``True``/``False``/``None`` (unknown)."""
    if value is None or value is True or value is False:
        return value
    return bool(value)


def logical_not(value: Any) -> bool | None:
    result = truth(value)
    return None if result is None else not result


def and3(values: Iterable[Any]) -> bool | None:
    """Three-valued conjunction of already evaluated values."""
    result: bool | None = True
    for value in values:
        current = truth(value)
        if current is False:
            return False
        if current is None:
            result = None
    return result


def is_bool(value: Any, expected: bool, negated: bool) -> bool:
    """``value is [not] true|false``; never ``None``."""
    matches = truth(value) is expected
    return not matches if negated else matches


# -- arithmetic ------------------------------------------------------------------


def _mixed(op: Callable[[Any, Any], Any], symbol: str, a: Any, b: Any) -> Any:
    """Retry ``op`` after widening Decimal/float mixtures, else raise."""
    if isinstance(a, decimal.Decimal) and isinstance(b, float) or isinstance(a, float) and isinstance(b, decimal.Decimal):
        return op(float(a), float(b))
    raise ExpressionError(f"cannot apply {symbol!r} to {type_name(a)} and {type_name(b)}")


def _arith(op: Callable[[Any, Any], Any], symbol: str, a: Any, b: Any) -> Any:
    try:
        return op(a, b)
    except ZeroDivisionError:
        return None
    except TypeError:
        try:
            return _mixed(op, symbol, a, b)
        except ZeroDivisionError:
            return None
    except OverflowError:
        raise ExpressionError(f"numeric overflow in {type_name(a)} {symbol} {type_name(b)}") from None
    except decimal.InvalidOperation:
        raise ExpressionError(f"invalid decimal operation {a!r} {symbol} {b!r}") from None


def add(a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    return _arith(operator.add, "+", a, b)


def sub(a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    if isinstance(a, _dt.datetime) != isinstance(b, _dt.datetime) and isinstance(a, _dt.date) and isinstance(b, _dt.date):
        a, b = _align_temporal(a, b)
    return _arith(operator.sub, "-", a, b)


def mul(a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    return _arith(operator.mul, "*", a, b)


def div(a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    return _arith(operator.truediv, "/", a, b)


def mod(a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    if isinstance(a, (str, bytes)):
        raise ExpressionError(f"cannot apply '%' to {type_name(a)} and {type_name(b)}")
    return _arith(operator.mod, "%", a, b)


def neg(a: Any) -> Any:
    if a is None:
        return None
    try:
        return -a
    except TypeError:
        raise ExpressionError(f"cannot negate a {type_name(a)} value") from None


def pos(a: Any) -> Any:
    if a is None:
        return None
    if isinstance(a, bool) or not isinstance(a, (int, float, decimal.Decimal, _dt.timedelta)):
        raise ExpressionError(f"unary '+' needs a number, not {type_name(a)}")
    return a


def to_text(value: Any) -> str:
    """Text form used by ``||`` and string functions.

    Booleans render as ``true``/``false``, lists and maps as JSON, bytes are
    decoded as UTF-8; everything else uses ``str``.
    """
    if isinstance(value, str):
        return value
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, default=str)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


def concat(a: Any, b: Any) -> Any:
    """``a || b``: list concatenation for two lists, otherwise text concatenation."""
    if a is None or b is None:
        return None
    if isinstance(a, list) and isinstance(b, list):
        return a + b
    return to_text(a) + to_text(b)


ARITHMETIC: dict[str, Callable[[Any, Any], Any]] = {
    "+": add,
    "-": sub,
    "*": mul,
    "/": div,
    "%": mod,
    "||": concat,
}
UNARY: dict[str, Callable[[Any], Any]] = {"-": neg, "+": pos}


# -- comparison ------------------------------------------------------------------

_UTC = _dt.timezone.utc


def _align_temporal(a: Any, b: Any) -> tuple[Any, Any]:
    """Make date/datetime and naive/aware datetimes comparable."""
    if isinstance(a, _dt.datetime) and not isinstance(b, _dt.datetime) and isinstance(b, _dt.date):
        b = _dt.datetime(b.year, b.month, b.day, tzinfo=a.tzinfo)
    elif isinstance(b, _dt.datetime) and not isinstance(a, _dt.datetime) and isinstance(a, _dt.date):
        a = _dt.datetime(a.year, a.month, a.day, tzinfo=b.tzinfo)
    if isinstance(a, _dt.datetime) and isinstance(b, _dt.datetime):
        if (a.tzinfo is None) != (b.tzinfo is None):
            # Naive timestamps are interpreted as UTC when mixed with aware ones.
            if a.tzinfo is None:
                a = a.replace(tzinfo=_UTC)
            else:
                b = b.replace(tzinfo=_UTC)
    return a, b


def _parse_like(template: Any, text: str) -> Any:
    """Parse ``text`` into the temporal type of ``template``."""
    try:
        if isinstance(template, _dt.datetime):
            return parse_datetime(text)
        if isinstance(template, _dt.date):
            return parse_date(text)
        if isinstance(template, _dt.time):
            return parse_time(text)
        return parse_interval(text)
    except (TypeCoercionError, ExpressionError):
        raise ExpressionError(f"cannot compare {type_name(template)} with string {text!r}") from None


_TEMPORAL = (_dt.date, _dt.time, _dt.timedelta)


def align(a: Any, b: Any) -> tuple[Any, Any]:
    """Coerce two non-null operands of different types to comparable values."""
    if isinstance(a, _TEMPORAL):
        if isinstance(b, str):
            return a, _parse_like(a, b)
        return _align_temporal(a, b)
    if isinstance(b, _TEMPORAL):
        if isinstance(a, str):
            return _parse_like(b, a), b
        return _align_temporal(a, b)
    return a, b


def _ordering(op: Callable[[Any, Any], bool], symbol: str) -> Callable[[Any, Any], Any]:
    def compare(a: Any, b: Any) -> Any:
        if a is None or b is None:
            return None
        if type(a) is not type(b):
            a, b = align(a, b)
        try:
            return op(a, b)
        except TypeError:
            raise ExpressionError(f"cannot compare {type_name(a)} with {type_name(b)} using {symbol!r}") from None

    compare.__name__ = f"compare_{op.__name__}"
    return compare


def eq(a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    if type(a) is not type(b):
        a, b = align(a, b)
    return a == b


def ne(a: Any, b: Any) -> Any:
    result = eq(a, b)
    return None if result is None else not result


lt = _ordering(operator.lt, "<")
le = _ordering(operator.le, "<=")
gt = _ordering(operator.gt, ">")
ge = _ordering(operator.ge, ">=")

COMPARISON: dict[str, Callable[[Any, Any], Any]] = {"=": eq, "!=": ne, "<": lt, "<=": le, ">": gt, ">=": ge}


def is_distinct(a: Any, b: Any, negated: bool = False) -> bool:
    """Null-safe inequality: two nulls are not distinct, null and a value are."""
    if a is None or b is None:
        distinct = (a is None) != (b is None)
    else:
        distinct = not eq(a, b)
    return not distinct if negated else distinct


def in_list(value: Any, items: Iterable[Any], negated: bool = False) -> bool | None:
    """SQL ``IN``: true on a match, null if no match but a null item, else false."""
    if value is None:
        return None
    saw_null = False
    for item in items:
        if item is None:
            saw_null = True
        elif eq(value, item):
            return not negated
    if saw_null:
        return None
    return negated


def between(value: Any, low: Any, high: Any, negated: bool = False) -> bool | None:
    """Inclusive range test with three-valued logic."""
    result = and3((ge(value, low), le(value, high)))
    if result is None:
        return None
    return not result if negated else result


# -- pattern matching ---------------------------------------------------------------


@functools.lru_cache(maxsize=512)
def like_pattern(pattern: str, case_insensitive: bool = False) -> re.Pattern[str]:
    """Translate a LIKE pattern (``%``, ``_``, backslash escapes) to a regex."""
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        ch = pattern[index]
        if ch == "\\" and index + 1 < len(pattern):
            parts.append(re.escape(pattern[index + 1]))
            index += 2
            continue
        if ch == "%":
            parts.append(".*")
        elif ch == "_":
            parts.append(".")
        else:
            parts.append(re.escape(ch))
        index += 1
    flags = re.DOTALL | (re.IGNORECASE if case_insensitive else 0)
    return re.compile("".join(parts), flags)


@functools.lru_cache(maxsize=512)
def compile_regex(pattern: str, case_insensitive: bool = False) -> re.Pattern[str]:
    """Compile and cache a regular expression, reporting syntax errors clearly."""
    try:
        return re.compile(pattern, re.IGNORECASE if case_insensitive else 0)
    except re.error as exc:
        raise ExpressionError(f"invalid regular expression {pattern!r}: {exc}") from None


def _pattern_text(pattern: Any, what: str) -> str:
    if not isinstance(pattern, str):
        raise ExpressionError(f"{what} pattern must be a string, not {type_name(pattern)}")
    return pattern


def like(value: Any, pattern: Any, negated: bool = False, case_insensitive: bool = False) -> bool | None:
    if value is None or pattern is None:
        return None
    regex = like_pattern(_pattern_text(pattern, "like"), case_insensitive)
    matched = regex.fullmatch(to_text(value)) is not None
    return not matched if negated else matched


def regex_match(value: Any, pattern: Any, negated: bool = False, case_insensitive: bool = False) -> bool | None:
    if value is None or pattern is None:
        return None
    regex = compile_regex(_pattern_text(pattern, "regular expression"), case_insensitive)
    matched = regex.search(to_text(value)) is not None
    return not matched if negated else matched


# -- structured access ---------------------------------------------------------------

_MEMBER_ATTRIBUTES: dict[type, frozenset[str]] = {
    _dt.datetime: frozenset({"year", "month", "day", "hour", "minute", "second", "microsecond"}),
    _dt.date: frozenset({"year", "month", "day"}),
    _dt.time: frozenset({"hour", "minute", "second", "microsecond"}),
    _dt.timedelta: frozenset({"days", "seconds", "microseconds"}),
}


def get_member(obj: Any, name: str) -> Any:
    """``obj.name``: map lookup (missing keys give null) or a temporal component."""
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(name)
    for kind, attributes in _MEMBER_ATTRIBUTES.items():
        if isinstance(obj, kind):
            if name in attributes:
                return getattr(obj, name)
            if isinstance(obj, _dt.timedelta) and name == "total_seconds":
                return obj.total_seconds()
            raise ExpressionError(
                f"{type_name(obj)} values have no field {name!r}",
                details={"hint": "available: " + ", ".join(sorted(attributes))},
            )
    raise ExpressionError(f"cannot read field {name!r} of a {type_name(obj)} value")


def get_index(obj: Any, key: Any) -> Any:
    """``obj[key]``: zero-based (negative from the end) for sequences, key lookup for maps.

    Out-of-range positions and missing keys give null.
    """
    if obj is None or key is None:
        return None
    if isinstance(obj, Mapping):
        try:
            return obj.get(key)
        except TypeError:
            raise ExpressionError(f"a {type_name(key)} value cannot be used as a map key") from None
    if isinstance(obj, (list, tuple, str, bytes)):
        if isinstance(key, float) and key.is_integer():
            key = int(key)
        if isinstance(key, bool) or not isinstance(key, int):
            raise ExpressionError(f"{type_name(obj)} index must be an integer, not {type_name(key)}")
        try:
            return obj[key]
        except IndexError:
            return None
    raise ExpressionError(f"cannot index a {type_name(obj)} value")


# -- casts ---------------------------------------------------------------------------


def cast_value(value: Any, target: DataType, safe: bool = False) -> Any:
    """``cast(value as target)``; with ``safe`` (``try_cast``) failures give null."""
    if value is None:
        return None
    try:
        if target is DataType.DURATION and isinstance(value, str):
            return parse_interval(value)
        return coerce(value, target)
    except (TypeCoercionError, ExpressionError, ValueError, TypeError, OverflowError) as exc:
        if safe:
            return None
        reason = exc.message if isinstance(exc, (TypeCoercionError, ExpressionError)) else str(exc)
        raise ExpressionError(f"cannot cast {value!r} to {target.value}: {reason}") from None


def missing_column(name: str, row: Mapping[str, Any], position: int | None = None) -> ExpressionError:
    """Error raised when a row has no value for a referenced column."""
    hint = did_you_mean(name, [str(key) for key in row.keys()]) if hasattr(row, "keys") else None
    details: dict[str, Any] = {"column": name}
    if hint:
        details["hint"] = hint
    return ExpressionError(f"unknown column {name!r}", position=position, details=details)
