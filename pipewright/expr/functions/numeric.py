"""Mathematical functions.

Integers, floats and decimals are all accepted.  Results keep the input type
where that is meaningful (``abs``, ``round``, ``trunc``); transcendental
functions return floats (decimals for decimal input where Python supports it).
Domain errors such as ``sqrt(-1)`` or ``ln(0)`` yield null, matching the
"division by zero is null" rule of the operators.
"""

from __future__ import annotations

import decimal
import math
import random as _random
from typing import Any, Sequence

from ...core.errors import ExpressionError
from ...core.types import DataType
from ..runtime import gt, lt, mod as _mod
from .base import common_type, same_as_first, scalar

_NUMBER = (int, float, decimal.Decimal)


def _number(value: Any, name: str) -> int | float | decimal.Decimal:
    if not isinstance(value, _NUMBER):
        raise ExpressionError(f"{name}() expects a number, got {type(value).__name__} {value!r}")
    return value


def _float_or_decimal(arg_types: Sequence[DataType]) -> DataType:
    return DataType.DECIMAL if arg_types and arg_types[0] is DataType.DECIMAL else DataType.FLOAT


@scalar("abs", "x:number", returns=same_as_first, category="math")
def abs_(x: Any) -> Any:
    """Absolute value."""
    return abs(_number(x, "abs"))


@scalar("round", "x:number", "digits:number?", returns=same_as_first, category="math")
def round_(x: Any, digits: Any = 0) -> Any:
    """Round to ``digits`` decimal places using round-half-even (Python's ``round``)."""
    return round(_number(x, "round"), int(digits))


@scalar("floor", "x:number", returns=DataType.INT, category="math")
def floor(x: Any) -> int:
    """Largest integer not greater than ``x``."""
    return math.floor(_number(x, "floor"))


@scalar("ceil", "x:number", returns=DataType.INT, category="math", aliases=("ceiling",))
def ceil(x: Any) -> int:
    """Smallest integer not less than ``x``."""
    return math.ceil(_number(x, "ceil"))


@scalar("trunc", "x:number", "digits:int?", returns=same_as_first, category="math", aliases=("truncate",))
def trunc(x: Any, digits: Any = 0) -> Any:
    """Truncate towards zero, keeping ``digits`` decimal places (negative digits zero out tens, hundreds ...)."""
    value = _number(x, "trunc")
    places = int(digits)
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, decimal.Decimal):
        return value.scaleb(places).to_integral_value(rounding=decimal.ROUND_DOWN).scaleb(-places)
    if isinstance(value, int):
        if places >= 0:
            return value
        factor = 10 ** -places
        truncated = abs(value) // factor * factor
        return truncated if value >= 0 else -truncated
    if not math.isfinite(value):
        return value
    factor = 10.0**places
    return math.trunc(value * factor) / factor


@scalar("sqrt", "x:number", returns=_float_or_decimal, category="math")
def sqrt(x: Any) -> Any:
    """Square root; null for negative input."""
    value = _number(x, "sqrt")
    if value < 0:
        return None
    if isinstance(value, decimal.Decimal):
        return value.sqrt()
    return math.sqrt(value)


@scalar("pow", "base:number", "exponent:number", returns=_float_or_decimal, category="math", aliases=("power",))
def pow_(base: Any, exponent: Any) -> Any:
    """``base`` raised to ``exponent``; null when the result is undefined (e.g. ``pow(0, -1)``)."""
    b = _number(base, "pow")
    e = _number(exponent, "pow")
    try:
        if isinstance(b, decimal.Decimal) or isinstance(e, decimal.Decimal):
            return decimal.Decimal(b) ** decimal.Decimal(e)
        result = float(b) ** float(e)
    except (ZeroDivisionError, decimal.InvalidOperation):
        return None
    return None if isinstance(result, complex) else result


@scalar("exp", "x:number", returns=DataType.FLOAT, category="math")
def exp(x: Any) -> float:
    """``e`` raised to ``x``."""
    return math.exp(_number(x, "exp"))


@scalar("ln", "x:number", returns=DataType.FLOAT, category="math")
def ln(x: Any) -> float | None:
    """Natural logarithm; null for non-positive input."""
    value = _number(x, "ln")
    return math.log(value) if value > 0 else None


@scalar("log", "x:number", "base:number?", returns=DataType.FLOAT, category="math")
def log(x: Any, base: Any = None) -> float | None:
    """Logarithm of ``x`` to ``base`` (natural logarithm when omitted); null when undefined."""
    value = _number(x, "log")
    if value <= 0:
        return None
    if base is None:
        return math.log(value)
    b = _number(base, "log")
    if b <= 0 or b == 1:
        return None
    return math.log(value, b)


@scalar("log10", "x:number", returns=DataType.FLOAT, category="math")
def log10(x: Any) -> float | None:
    """Base-10 logarithm; null for non-positive input."""
    value = _number(x, "log10")
    return math.log10(value) if value > 0 else None
