"""Date and time functions.

Temporal arguments accept ``date`` and ``datetime`` values, ISO-like strings
(parsed with pipewright's usual rules) and, where a timestamp is expected,
Unix epoch seconds.  Units are given as strings and may be singular, plural
or abbreviated: ``'microsecond'``, ``'millisecond'``, ``'second'``,
``'minute'``, ``'hour'``, ``'day'``, ``'week'``, ``'month'``, ``'quarter'``,
``'year'``.

``now()`` and ``today()`` use UTC and are not deterministic, so the optimizer
never folds them into constants.
"""

from __future__ import annotations

import calendar
import datetime as _dt
from typing import Any, Sequence

from ...core.errors import ExpressionError, TypeCoercionError
from ...core.types import DataType, parse_date, parse_datetime
from .base import constant_string, scalar

_UTC = _dt.timezone.utc
_EPOCH = _dt.datetime(1970, 1, 1, tzinfo=_UTC)

_UNIT_ALIASES: dict[str, str] = {}
for _canonical, _spellings in {
    "microsecond": ("microsecond", "microseconds", "us", "usec"),
    "millisecond": ("millisecond", "milliseconds", "ms", "msec"),
    "second": ("second", "seconds", "sec", "secs", "s"),
    "minute": ("minute", "minutes", "min", "mins"),
    "hour": ("hour", "hours", "hr", "hrs", "h"),
    "day": ("day", "days", "d"),
    "week": ("week", "weeks", "w"),
    "month": ("month", "months", "mon", "mons"),
    "quarter": ("quarter", "quarters", "q"),
    "year": ("year", "years", "yr", "yrs", "y"),
}.items():
    for _spelling in _spellings:
        _UNIT_ALIASES[_spelling] = _canonical

_FIXED_UNITS: dict[str, _dt.timedelta] = {
    "microsecond": _dt.timedelta(microseconds=1),
    "millisecond": _dt.timedelta(milliseconds=1),
    "second": _dt.timedelta(seconds=1),
    "minute": _dt.timedelta(minutes=1),
    "hour": _dt.timedelta(hours=1),
    "day": _dt.timedelta(days=1),
    "week": _dt.timedelta(weeks=1),
}
_MONTHS_PER_UNIT = {"month": 1, "quarter": 3, "year": 12}
_SUB_DAY = frozenset({"microsecond", "millisecond", "second", "minute", "hour"})


def normalize_unit(unit: Any) -> str:
    """Canonical unit name for any accepted spelling."""
    key = str(unit).strip().lower()
    try:
        return _UNIT_ALIASES[key]
    except KeyError:
        raise ExpressionError(
            f"unknown date unit {unit!r}",
            details={"hint": "use one of " + ", ".join(sorted(set(_UNIT_ALIASES.values())))},
        ) from None
