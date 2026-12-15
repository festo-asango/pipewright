"""Value helpers shared by validation rules, profiling and drift detection.

Rules see plain Python values straight from :class:`~pipewright.core.table.Table`
rows.  The helpers here normalise the handful of conversions every rule needs:
numbers for statistics, durations and timestamps for freshness checks, column
lists from ``column`` / ``columns`` options, and JSON-friendly renderings of
arbitrary values for reports.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import math
from typing import Any, Iterable, Mapping, Sequence

from ..core.errors import ConfigError, TypeCoercionError
from ..core.table import hashable
from ..core.types import is_null, parse_datetime, parse_duration

UTC = _dt.timezone.utc


def as_float(value: Any) -> float | None:
    """Return ``value`` as a float, or ``None`` for nulls and non-numbers.

    Booleans are deliberately not treated as numbers so that a ``True`` in a
    numeric column is reported rather than silently counted as ``1``.
    """
    if is_null(value) or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, decimal.Decimal)):
        result = float(value)
        return None if math.isnan(result) else result
    return None


def numeric_values(values: Iterable[Any]) -> list[float]:
    """Finite and infinite numeric values of ``values`` as floats, skipping the rest."""
    out: list[float] = []
    for value in values:
        number = as_float(value)
        if number is not None:
            out.append(number)
    return out


def finite_values(values: Iterable[Any]) -> list[float]:
    """Like :func:`numeric_values` but also drops infinities."""
    return [v for v in numeric_values(values) if math.isfinite(v)]


def is_blank(value: Any) -> bool:
    """True for nulls and strings containing only whitespace."""
    if is_null(value):
        return True
    return isinstance(value, str) and not value.strip()
