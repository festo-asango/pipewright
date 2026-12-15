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


def _format_offset(offset: _dt.timedelta) -> str:
    total = int(offset.total_seconds() // 60)
    sign = "+" if total >= 0 else "-"
    hours, minutes = divmod(abs(total), 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def format_time(value: Any, pattern: str = TIME_PATTERN) -> str:
    """Format a time of day (datetimes use their time part)."""
    if isinstance(value, _dt.datetime):
        value = value.time()
    elif isinstance(value, str):
        value = parse_time(value)
    elif not isinstance(value, _dt.time):
        raise TypeCoercionError(value, "time")
    return value.strftime(pattern)


def _split(seconds: float) -> list[tuple[str, str, int]]:
    parts = []
    remaining = int(seconds)
    for short, long, size in _UNITS:
        count, remaining = divmod(remaining, int(size))
        parts.append((short, long, count))
    return parts


def _subsecond(seconds: float, sign: str) -> str:
    if seconds == 0:
        return "0s"
    if seconds < 1e-3:
        return f"{sign}{seconds * 1e6:.3g}µs"
    return f"{sign}{seconds * 1000:.3g}ms"


def format_duration(value: Any, style: str = "compact", *, max_units: int = 2, precision: int = 1) -> str:
    """Format an elapsed time.

    Styles:

    * ``compact`` - ``1h 2m``; at most ``max_units`` units, sub-second values
      as ``250ms`` / ``12µs`` and short values with ``precision`` decimals (``4.2s``).
    * ``clock`` - ``1:02:03`` (``2d 01:02:03`` past a day, fractions kept).
    * ``long`` - ``1 hour, 2 minutes``.
    * ``iso`` - ISO 8601, ``PT1H2M3S``.
    * ``seconds`` - total seconds with ``precision`` decimals, ``3723.0s``.
    """
    if style not in DURATION_STYLES:
        raise ConfigError(f"unknown duration style {style!r}", details={"available": list(DURATION_STYLES)})
    if max_units < 1:
        raise ConfigError("max_units must be at least 1", details={"max_units": max_units})
    total = to_timedelta(value).total_seconds()
    sign = "-" if total < 0 else ""
    total = abs(total)
    if style == "seconds":
        return f"{sign}{total:.{precision}f}s"
    if style == "iso":
        return sign + _iso_duration(total)
    if style == "clock":
        return sign + _clock_duration(total)
    if style == "long":
        return sign + _long_duration(total, max_units)
    if total < 1:
        return _subsecond(total, sign)
    if total < 60:
        text = f"{total:.{precision}f}".rstrip("0").rstrip(".") if precision else str(round(total))
        return f"{sign}{text}s"
    parts = [f"{count}{short}" for short, _, count in _split(round(total)) if count]
    return sign + " ".join(parts[:max_units])


def _clock_duration(total: float) -> str:
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    whole = int(secs)
    fraction = secs - whole
    seconds_text = f"{whole:02d}"
    if fraction >= 0.0005:
        seconds_text += f"{fraction:.3f}"[1:]
    if days:
        return f"{int(days)}d {int(hours):02d}:{int(minutes):02d}:{seconds_text}"
    return f"{int(hours)}:{int(minutes):02d}:{seconds_text}"


def _long_duration(total: float, max_units: int) -> str:
    if total < 1:
        millis = round(total * 1000)
        return f"{millis} millisecond{'s' if millis != 1 else ''}"
    parts = [f"{count} {long}{'s' if count != 1 else ''}" for _, long, count in _split(round(total)) if count]
    return ", ".join(parts[:max_units])


def _iso_duration(total: float) -> str:
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    out = "P"
    if days:
        out += f"{int(days)}D"
    clock = ""
    if hours:
        clock += f"{int(hours)}H"
    if minutes:
        clock += f"{int(minutes)}M"
    if secs or not (days or clock):
        clock += (f"{secs:.3f}".rstrip("0").rstrip(".") if secs % 1 else str(int(secs))) + "S"
    return out + ("T" + clock if clock else "")
