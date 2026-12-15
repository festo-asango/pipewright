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
