"""Typed literals: ``date '...'``, ``timestamp '...'``, ``time '...'`` and ``interval '...'``.

Intervals are represented as :class:`datetime.timedelta` (the canonical
Python type of :attr:`DataType.DURATION`).  The textual form accepts
SQL-style unit lists (``'1 day 2 hours'``, ``'-90 minutes'``,
``'1.5 hours'``), clock notation (``'01:30:00'``) and everything
:func:`pipewright.core.types.parse_duration` understands (``'PT1H30M'``,
``'1h30m'``, ``'90'`` seconds).  Calendar units (months, years) have no fixed
length and are rejected in favour of ``date_add(value, n, 'month')``.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any

from ..core.errors import ExpressionError, TypeCoercionError
from ..core.types import parse_date, parse_datetime, parse_duration, parse_time

#: Interval unit spellings mapped to their length in microseconds.
INTERVAL_UNITS: dict[str, int] = {}
for _names, _micros in (
    (("microsecond", "microseconds", "us", "usec", "usecs"), 1),
    (("millisecond", "milliseconds", "ms", "msec", "msecs"), 1_000),
    (("second", "seconds", "sec", "secs", "s"), 1_000_000),
    (("minute", "minutes", "min", "mins", "m"), 60_000_000),
    (("hour", "hours", "hr", "hrs", "h"), 3_600_000_000),
    (("day", "days", "d"), 86_400_000_000),
    (("week", "weeks", "w"), 604_800_000_000),
):
    for _name in _names:
        INTERVAL_UNITS[_name] = _micros

CALENDAR_UNITS = frozenset({"month", "months", "mon", "mons", "year", "years", "yr", "yrs", "y", "quarter", "quarters"})

_PART_RE = re.compile(r"\s*([+-]?\s*(?:\d+(?:\.\d*)?|\.\d+))\s*([A-Za-z]+)\s*,?")
_CLOCK_RE = re.compile(r"^\s*([+-])?(\d+):(\d{1,2})(?::(\d{1,2}(?:\.\d+)?))?\s*$")


def parse_interval(text: str) -> _dt.timedelta:
    """Parse interval text into a :class:`~datetime.timedelta`.

    Raises :class:`ExpressionError` with a hint when the text uses calendar
    units or cannot be understood.
    """
    stripped = text.strip()
    if not stripped:
        raise ExpressionError("empty interval")
    clock = _CLOCK_RE.match(stripped)
    if clock:
        sign, hours, minutes, seconds = clock.groups()
        delta = _dt.timedelta(hours=int(hours), minutes=int(minutes), seconds=float(seconds or 0))
        return -delta if sign == "-" else delta
    parts = _unit_parts(stripped)
    if parts is not None:
        return parts
    try:
        return parse_duration(stripped)
    except TypeCoercionError:
        raise ExpressionError(
            f"cannot parse interval {text!r}",
            details={"hint": "use e.g. '5 minutes', '1 day 2 hours', '01:30:00' or 'PT1H'"},
        ) from None


def _unit_parts(text: str) -> _dt.timedelta | None:
    """Parse ``<number> <unit>`` sequences; ``None`` if the text is not of that form."""
    total = 0.0
    pos = 0
    matched = False
    while pos < len(text):
        match = _PART_RE.match(text, pos)
        if not match or match.end() == pos:
            return None
        number, unit = match.groups()
        unit = unit.lower()
        if unit in CALENDAR_UNITS:
            raise ExpressionError(
                f"interval unit {unit!r} has no fixed length",
                details={"hint": f"use date_add(value, n, '{unit.rstrip('s')}') for calendar arithmetic"},
            )
        if unit not in INTERVAL_UNITS:
            if matched or len(unit) > 1:
                raise ExpressionError(
                    f"unknown interval unit {unit!r}",
                    details={"hint": "units: microseconds, milliseconds, seconds, minutes, hours, days, weeks"},
                )
            return None
        total += float(number.replace(" ", "")) * INTERVAL_UNITS[unit]
        matched = True
        pos = match.end()
    if not matched:
        return None
    return _dt.timedelta(microseconds=round(total))


def format_interval(delta: _dt.timedelta) -> str:
    """Render ``delta`` in the unit-list form accepted by :func:`parse_interval`.

    Negative intervals put the sign on every component (``'-1 days -2 hours'``)
    so the text parses back to the same value.
    """
    micros = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    if micros == 0:
        return "0 seconds"
    sign = "-" if micros < 0 else ""
    micros = abs(micros)
    days, micros = divmod(micros, 86_400_000_000)
    hours, micros = divmod(micros, 3_600_000_000)
    minutes, micros = divmod(micros, 60_000_000)
    seconds, micros = divmod(micros, 1_000_000)
    parts: list[str] = []
    for amount, unit in ((days, "day"), (hours, "hour"), (minutes, "minute")):
        if amount:
            parts.append(f"{sign}{amount} {unit}{'' if amount == 1 else 's'}")
    if seconds or micros:
        if micros:
            text = f"{seconds}.{micros:06d}".rstrip("0")
            parts.append(f"{sign}{text} seconds")
        else:
            parts.append(f"{sign}{seconds} second{'' if seconds == 1 else 's'}")
    return " ".join(parts)


def parse_typed_literal(kind: str, text: str) -> Any:
    """Convert the string of a typed literal (``date``, ``timestamp``, ``time``, ``interval``)."""
    kind = kind.lower()
    if kind == "date":
        try:
            return _dt.date.fromisoformat(text.strip())
        except ValueError:
            return parse_date(text)
    if kind == "timestamp":
        return parse_datetime(text)
    if kind == "time":
        return parse_time(text)
    if kind == "interval":
        return parse_interval(text)
    raise ExpressionError(f"unknown literal type {kind!r}")


def literal_prefix(value: Any) -> str | None:
    """The typed-literal keyword that renders ``value``, or ``None`` if not temporal."""
    if isinstance(value, _dt.datetime):
        return "timestamp"
    if isinstance(value, _dt.date):
        return "date"
    if isinstance(value, _dt.time):
        return "time"
    if isinstance(value, _dt.timedelta):
        return "interval"
    return None


def temporal_text(value: Any) -> str:
    """Text placed inside the quotes of a typed literal for ``value``."""
    if isinstance(value, _dt.timedelta):
        return format_interval(value)
    return value.isoformat()
