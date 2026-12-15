"""Date, datetime, time and duration formatting for reports.

Inputs may be real :mod:`datetime` objects or ISO-like strings, which are
parsed with the core parsers.  Durations accept :class:`datetime.timedelta`
or a number of seconds, so run summaries can pass raw floats straight from
timers.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import math
from typing import Any

from ..core.errors import ConfigError, TypeCoercionError
from ..core.types import parse_date, parse_datetime, parse_duration, parse_time

DATE_PATTERN = "%Y-%m-%d"
DATETIME_PATTERN = "%Y-%m-%d %H:%M:%S"
TIME_PATTERN = "%H:%M:%S"

DURATION_STYLES = ("compact", "clock", "long", "iso", "seconds")

_UNITS: tuple[tuple[str, str, float], ...] = (
    ("d", "day", 86400.0),
    ("h", "hour", 3600.0),
    ("m", "minute", 60.0),
    ("s", "second", 1.0),
)


def to_date(value: Any) -> _dt.date:
    """Accept a date, a datetime (its date part) or a parseable string."""
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, str):
        return parse_date(value)
    raise TypeCoercionError(value, "date")


def to_datetime(value: Any) -> _dt.datetime:
    """Accept a datetime, a date (midnight), epoch seconds or a parseable string."""
    if isinstance(value, _dt.datetime):
        return value
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _dt.datetime.fromtimestamp(value, tz=_dt.timezone.utc)
    if isinstance(value, str):
        return parse_datetime(value)
    raise TypeCoercionError(value, "datetime")
