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


@scalar("to_string", "value:any", returns=DataType.STRING, category="conversion", aliases=("to_str", "to_char"))
def to_string(value: Any) -> str | None:
    """Canonical text form (ISO dates, ``true``/``false``, JSON for lists and maps)."""
    return _try(value, DataType.STRING)


@scalar("to_bool", "value:any", returns=DataType.BOOL, category="conversion", aliases=("to_boolean",))
def to_bool(value: Any) -> bool | None:
    """Boolean conversion accepting ``yes``/``no``, ``1``/``0``, ``on``/``off`` ...; else null."""
    return _try(value, DataType.BOOL)


def _check_format(args: list[Any]) -> str | None:
    fmt = constant_string(args, 1)
    if fmt is not None and "%" not in fmt:
        return f"date format {fmt!r} contains no strftime directives such as %Y or %d"
    return None


@scalar("to_date", "value:any", "format:string?", returns=DataType.DATE, category="conversion", validator=_check_format)
def to_date(value: Any, fmt: str | None = None) -> _dt.date | None:
    """Date conversion, optionally with an explicit ``strptime`` format; null on failure."""
    if fmt is not None:
        if not isinstance(value, str):
            return _try(value, DataType.DATE)
        try:
            return _dt.datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            return None
    return _try(value, DataType.DATE)


@scalar("is_number", "value:any", returns=DataType.BOOL, category="conversion", propagate_nulls=False)
def is_number(value: Any) -> bool:
    """True for numeric values and strings that parse as a finite number."""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, decimal.Decimal)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        parsed = _try(value, DataType.FLOAT)
        return parsed is not None and math.isfinite(parsed)
    return False


@scalar("is_date", "value:any", returns=DataType.BOOL, category="conversion", propagate_nulls=False)
def is_date(value: Any) -> bool:
    """True for date/datetime values and strings that parse as a date."""
    if isinstance(value, _dt.date):
        return True
    if isinstance(value, str) and value.strip():
        try:
            parse_date(value)
        except TypeCoercionError:
            return False
        return True
    return False
