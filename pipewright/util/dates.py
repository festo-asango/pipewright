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
