"""Calendar arithmetic: ranges, month stepping, ISO weeks, quarters, fiscal periods and time zones.

Functions accept dates and datetimes; period boundaries have the input's
type (a ``datetime`` keeps its time zone).
"""

from __future__ import annotations

import calendar
import dataclasses
import datetime as dt
import re
from typing import Iterator, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..core.errors import ConfigError
from .errors import ParseError

__all__ = [
    "UNIT_ALIASES", "FiscalCalendar", "FiscalPeriod", "add_months", "as_date", "date_range", "days_in_month", "end_of",
    "get_zone", "iso_week", "iso_week_range", "localize", "parse_step", "quarter", "quarter_range", "start_of", "to_timezone",
]

D = TypeVar("D", dt.date, dt.datetime)

_UNITS = ("day", "week", "month", "quarter", "year", "hour", "minute")
_STEP_RE = re.compile(r"^\s*(?P<n>[+-]?\d+)?\s*(?P<unit>[a-zA-Z]+)\s*$")
# Unit spellings accepted in steps and relative offsets, mapped to their canonical plural.
UNIT_ALIASES = {
    alias: unit
    for unit, aliases in {
        "seconds": "s sec secs second", "minutes": "m min mins minute", "hours": "h hr hrs hour", "days": "d day",
        "weeks": "w wk wks week", "months": "mo mon month", "quarters": "q quarter", "years": "y yr yrs year",
    }.items()
    for alias in (unit, *aliases.split())
}


def parse_step(step: str | dt.timedelta | int) -> tuple[int, dt.timedelta]:
    """Parse ``"3d"``, ``"2 weeks"``, ``"1mo"``, ``"1q"``, ``"-1y"`` into ``(months, timedelta)``.

    Months vary in length, so month-based steps are kept separate from the
    fixed part.  An integer means a number of days.
    """
    if isinstance(step, dt.timedelta):
        return 0, step
    if isinstance(step, int):
        return 0, dt.timedelta(days=step)
    match = _STEP_RE.match(step)
    unit = UNIT_ALIASES.get(match.group("unit").lower()) if match else None
    if match is None or unit is None:
        raise ParseError(f"cannot parse step {step!r}; expected e.g. '1d', '2w', '1mo', '1q', '1y' or '6h'", text=step)
    n = int(match.group("n") or 1)
    months = {"months": 1, "quarters": 3, "years": 12}.get(unit)
    if months is not None:
        return n * months, dt.timedelta(0)
    return 0, dt.timedelta(**{unit: n})


def as_date(value: dt.date | str) -> dt.date:
    """Coerce a date, datetime (time dropped) or ISO 8601 string to a ``date``."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(value.strip()[:10])
    except (ValueError, AttributeError):
        raise ParseError(f"cannot parse date {value!r}; expected YYYY-MM-DD", text=str(value)) from None


def days_in_month(year: int, month: int) -> int:
    """Number of days in ``month`` of ``year``."""
    return calendar.monthrange(year, month)[1]


def add_months(value: D, months: int) -> D:
    """Shift by whole months, clamping the day: Jan 31 + 1 month -> Feb 28/29."""
    index = value.year * 12 + (value.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    if not dt.MINYEAR <= year <= dt.MAXYEAR:
        raise ConfigError("date out of range after adding months", details={"value": str(value), "months": months})
    return value.replace(year=year, month=month, day=min(value.day, days_in_month(year, month)))


def date_range(start: D, end: D, step: str | dt.timedelta | int = "1d", *, inclusive: bool = True) -> Iterator[D]:
    """Yield values from ``start`` towards ``end`` in ``step`` increments (see :func:`parse_step`).

    Month-based steps are computed from ``start`` each time so that a range
    starting on the 31st does not drift to the 28th after February.
    Negative steps count backwards; ``end`` is included when it is hit
    exactly and ``inclusive`` is true.
    """
    months, delta = parse_step(step)
    if months == 0 and not delta:
        raise ConfigError("date_range step must not be zero", details={"step": str(step)})
    backwards = months < 0 or (months == 0 and delta < dt.timedelta(0))
    k = 0
    while True:
        current = add_months(start, months * k) + delta * k
        if (current < end if backwards else current > end) or (current == end and not inclusive):
            return
        yield current
        k += 1


def _with_date(value: D, day: dt.date) -> D:
    if isinstance(value, dt.datetime):
        return value.replace(year=day.year, month=day.month, day=day.day, hour=0, minute=0, second=0, microsecond=0)
    return day  # type: ignore[return-value]


def start_of(value: D, unit: str, *, week_start: int = 0) -> D:
    """First instant of the ``unit`` (day, week, month, quarter, year, hour, minute) containing ``value``.

    ``week_start`` is the first weekday of a week (0 = Monday, 6 = Sunday).
    For plain dates ``"hour"`` and ``"minute"`` return the date unchanged.
    """
    if unit not in _UNITS:
        raise ConfigError(f"unknown period unit {unit!r}; expected one of {', '.join(_UNITS)}", details={"unit": unit})
    if unit in ("hour", "minute"):
        if not isinstance(value, dt.datetime):
            return value
        if unit == "hour":
            return value.replace(minute=0, second=0, microsecond=0)
        return value.replace(second=0, microsecond=0)
    day = value.date() if isinstance(value, dt.datetime) else value
    if unit == "week":
        day = day - dt.timedelta(days=(day.weekday() - week_start) % 7)
    elif unit == "month":
        day = day.replace(day=1)
    elif unit == "quarter":
        day = day.replace(month=3 * ((day.month - 1) // 3) + 1, day=1)
    elif unit == "year":
        day = day.replace(month=1, day=1)
    return _with_date(value, day)


def end_of(value: D, unit: str, *, week_start: int = 0) -> D:
    """Last instant of the period: a date for dates, ``23:59:59.999999`` for datetimes."""
    start = start_of(value, unit, week_start=week_start)
    if unit in ("hour", "minute"):
        if not isinstance(value, dt.datetime):
            return value
        return start + dt.timedelta(hours=1 if unit == "hour" else 0, minutes=1 if unit == "minute" else 0, microseconds=-1)
    months = {"month": 1, "quarter": 3, "year": 12}.get(unit, 0)
    following = add_months(start, months) + dt.timedelta(days=7 if unit == "week" else 1 if unit == "day" else 0)
    return following - (dt.timedelta(microseconds=1) if isinstance(value, dt.datetime) else dt.timedelta(days=1))
