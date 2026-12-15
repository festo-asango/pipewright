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


def to_timedelta(value: Any) -> _dt.timedelta:
    """Accept a timedelta, a number of seconds or a duration string (``1h30m``)."""
    if isinstance(value, _dt.timedelta):
        return value
    if isinstance(value, bool):
        raise TypeCoercionError(value, "duration")
    if isinstance(value, (int, float, decimal.Decimal)):
        seconds = float(value)
        if not math.isfinite(seconds):
            raise TypeCoercionError(value, "duration", "non-finite number of seconds")
        return _dt.timedelta(seconds=seconds)
    if isinstance(value, str):
        return parse_duration(value)
    raise TypeCoercionError(value, "duration")


def _resolve_tz(tz: _dt.tzinfo | str | None) -> _dt.tzinfo | None:
    if tz is None or isinstance(tz, _dt.tzinfo):
        return tz
    lowered = tz.lower()
    if lowered in ("utc", "z"):
        return _dt.timezone.utc
    if lowered == "local":
        return _dt.datetime.now().astimezone().tzinfo
    sign = -1 if tz.startswith("-") else 1
    digits = tz.lstrip("+-").replace(":", "")
    if digits.isdigit() and len(digits) in (2, 4):
        hours, minutes = int(digits[:2]), int(digits[2:] or 0)
        return _dt.timezone(sign * _dt.timedelta(hours=hours, minutes=minutes))
    raise ConfigError(f"unsupported time zone {tz!r}; use 'utc', 'local' or an offset like '+02:00'")


def format_date(value: Any, pattern: str = DATE_PATTERN) -> str:
    """Format a date with a ``strftime`` pattern (ISO ``YYYY-MM-DD`` by default)."""
    return to_date(value).strftime(pattern)


def format_datetime(
    value: Any,
    pattern: str | None = None,
    *,
    tz: _dt.tzinfo | str | None = None,
    seconds: bool = True,
    show_zone: bool = True,
) -> str:
    """Format a datetime, optionally converting aware values to ``tz``.

    Without a pattern the output is ``YYYY-MM-DD HH:MM[:SS]`` followed by
    ``UTC`` or the UTC offset for aware values (when ``show_zone``).  Naive
    values are never converted because their zone is unknown.
    """
    moment = to_datetime(value)
    zone = _resolve_tz(tz)
    if zone is not None and moment.tzinfo is not None:
        moment = moment.astimezone(zone)
    if pattern is not None:
        return moment.strftime(pattern)
    text = moment.strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M")
    if show_zone and moment.tzinfo is not None:
        offset = moment.utcoffset()
        if offset == _dt.timedelta(0):
            text += " UTC"
        elif offset is not None:
            text += " " + _format_offset(offset)
    return text
