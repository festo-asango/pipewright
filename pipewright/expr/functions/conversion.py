"""Type helper functions: ``typeof``, ``to_int``, ``to_float``, ``to_decimal``,
``to_string``, ``to_bool``, ``to_date``, ``is_number`` and ``is_date``.

Unlike ``cast(... as ...)``, which raises on invalid input, the ``to_*``
helpers are forgiving: a value that cannot be converted becomes null.  They
use the same coercion rules as the rest of pipewright
(:func:`pipewright.core.types.coerce`), so ``to_int('1,234')`` is ``1234``
and ``to_bool('yes')`` is ``true``.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import math
from typing import Any

from ...core.errors import TypeCoercionError
from ...core.types import DataType, coerce, parse_date, type_of
from .base import constant_string, scalar


def _try(value: Any, dtype: DataType) -> Any:
    try:
        return coerce(value, dtype)
    except (TypeCoercionError, ValueError, TypeError, OverflowError, decimal.InvalidOperation):
        return None


@scalar("typeof", "value:any", returns=DataType.STRING, category="conversion", propagate_nulls=False)
def typeof(value: Any) -> str:
    """Logical type name of a value (``'null'``, ``'int'``, ``'string'`` ...)."""
    return type_of(value).value


@scalar("to_int", "value:any", returns=DataType.INT, category="conversion", aliases=("to_integer",))
def to_int(value: Any) -> int | None:
    """Integer conversion (fractions truncate); null if the value is not numeric."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return _try(value, DataType.INT)


@scalar("to_float", "value:any", returns=DataType.FLOAT, category="conversion", aliases=("to_double",))
def to_float(value: Any) -> float | None:
    """Floating point conversion; null if the value is not numeric."""
    return _try(value, DataType.FLOAT)


def _check_scale(args: list[Any]) -> str | None:
    if len(args) > 1 and isinstance(args[1], int) and not 0 <= args[1] <= 28:
        return "to_decimal() scale must be between 0 and 28"
    return None


@scalar(
    "to_decimal",
    "value:any",
    "scale:int?",
    returns=DataType.DECIMAL,
    category="conversion",
    aliases=("to_number",),
    validator=_check_scale,
)
def to_decimal(value: Any, scale: int | None = None) -> decimal.Decimal | None:
    """Exact decimal conversion, optionally rounded half-up to ``scale`` places."""
    result = _try(value, DataType.DECIMAL)
    if result is None or scale is None:
        return result
    quantum = decimal.Decimal(1).scaleb(-int(scale))
    return result.quantize(quantum, rounding=decimal.ROUND_HALF_UP)
