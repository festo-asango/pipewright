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
