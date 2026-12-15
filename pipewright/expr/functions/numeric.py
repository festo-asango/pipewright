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


@scalar("sign", "x:number", returns=DataType.INT, category="math")
def sign(x: Any) -> int:
    """-1, 0 or 1 according to the sign of ``x``."""
    value = _number(x, "sign")
    return (value > 0) - (value < 0)


@scalar("mod", "a:number", "b:number", returns=common_type, category="math")
def mod(a: Any, b: Any) -> Any:
    """Remainder with the sign of the divisor, like the ``%`` operator; null when ``b`` is 0."""
    return _mod(_number(a, "mod"), _number(b, "mod"))


@scalar("div", "a:number", "b:number", returns=DataType.INT, category="math")
def div(a: Any, b: Any) -> int | None:
    """Integer division rounding towards negative infinity; null when ``b`` is 0."""
    x, y = _number(a, "div"), _number(b, "div")
    if y == 0:
        return None
    if isinstance(x, float) or isinstance(y, float):
        return int(float(x) // float(y))
    return int(x // y)


def _extreme(values: Sequence[Any], better: Any) -> Any:
    best = None
    for value in values:
        if value is None:
            continue
        if best is None or better(value, best):
            best = value
    return best


@scalar("greatest", "values:any...", returns=common_type, category="math", propagate_nulls=False)
def greatest(*values: Any) -> Any:
    """Largest non-null argument (null if all are null)."""
    if not values:
        raise ExpressionError("greatest() needs at least one argument")
    return _extreme(values, gt)


@scalar("least", "values:any...", returns=common_type, category="math", propagate_nulls=False)
def least(*values: Any) -> Any:
    """Smallest non-null argument (null if all are null)."""
    if not values:
        raise ExpressionError("least() needs at least one argument")
    return _extreme(values, lt)


@scalar("clamp", "x:number", "low:number", "high:number", returns=common_type, category="math")
def clamp(x: Any, low: Any, high: Any) -> Any:
    """``x`` limited to the inclusive range ``[low, high]``."""
    if gt(low, high):
        raise ExpressionError(f"clamp() lower bound {low!r} is greater than upper bound {high!r}")
    if lt(x, low):
        return low
    if gt(x, high):
        return high
    return x


def _trig(name: str, fn: Any, domain: tuple[float, float] | None = None) -> None:
    """Register a one-argument float function; inputs outside ``domain`` give null."""

    def apply(x: Any) -> float | None:
        value = float(_number(x, name))
        if domain is not None and not domain[0] <= value <= domain[1]:
            return None
        return fn(value)

    apply.__name__ = name
    apply.__doc__ = f"{name}(x) on floats" + (f"; null outside [{domain[0]}, {domain[1]}]." if domain else ".")
    scalar(name, "x:number", returns=DataType.FLOAT, category="math")(apply)


for _name, _fn in (("sin", math.sin), ("cos", math.cos), ("tan", math.tan), ("atan", math.atan)):
    _trig(_name, _fn)
_trig("asin", math.asin, (-1.0, 1.0))
_trig("acos", math.acos, (-1.0, 1.0))
_trig("degrees", math.degrees)
_trig("radians", math.radians)


@scalar("atan2", "y:number", "x:number", returns=DataType.FLOAT, category="math")
def atan2(y: Any, x: Any) -> float:
    """Angle in radians between the positive x axis and the point ``(x, y)``."""
    return math.atan2(float(_number(y, "atan2")), float(_number(x, "atan2")))


@scalar("cbrt", "x:number", returns=DataType.FLOAT, category="math")
def cbrt(x: Any) -> float:
    """Real cube root (defined for negative numbers too)."""
    value = float(_number(x, "cbrt"))
    root = abs(value) ** (1.0 / 3.0)
    nearest = round(root)
    if nearest**3 == abs(value):
        root = float(nearest)
    return math.copysign(root, value)


@scalar("width_bucket", "x:number", "low:number", "high:number", "buckets:int", returns=DataType.INT, category="math")
def width_bucket(x: Any, low: Any, high: Any, buckets: Any) -> int:
    """Histogram bucket (1..``buckets``) of ``x`` for equal-width buckets over ``[low, high)``.

    Values below ``low`` give 0 and values at or above ``high`` give ``buckets + 1``.
    """
    count = int(buckets)
    lower, upper, value = float(low), float(high), float(_number(x, "width_bucket"))
    if count <= 0:
        raise ExpressionError(f"width_bucket() needs a positive bucket count, got {buckets!r}")
    if lower >= upper:
        raise ExpressionError("width_bucket() lower bound must be below the upper bound")
    if value < lower:
        return 0
    if value >= upper:
        return count + 1
    return int((value - lower) / (upper - lower) * count) + 1


@scalar("pi", returns=DataType.FLOAT, category="math")
def pi() -> float:
    """The constant π."""
    return math.pi


@scalar("random", "low:number?", "high:number?", returns=DataType.FLOAT, category="math", deterministic=False, aliases=("rand",))
def random(low: Any = None, high: Any = None) -> float:
    """Uniform random float in ``[0, 1)``, or in ``[low, high)`` when bounds are given."""
    if low is None:
        return _random.random()
    upper = 1.0 if high is None else float(high)
    return _random.uniform(float(low), upper)
