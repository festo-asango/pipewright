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
