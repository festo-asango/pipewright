"""Business-day arithmetic with rule-based holiday calendars.

A :class:`HolidayCalendar` is built from rules (fixed dates, "n-th weekday of
a month", offsets from Easter) and explicit dates, and computes the
holidays of any year on demand.  :class:`BusinessCalendar` combines it with
a weekend definition::

    cal = BusinessCalendar(holidays=us_federal_holidays())
    cal.add_business_days(date(2026, 12, 24), 1)   # skips Christmas -> 2026-12-28
"""

from __future__ import annotations

import abc
import calendar
import dataclasses
import datetime as dt
import threading
from typing import Iterable, Iterator

from ..core.errors import ConfigError
from .dates import add_months, as_date

__all__ = [
    "BusinessCalendar", "EasterHoliday", "FixedHoliday", "HolidayCalendar", "HolidayRule", "NthWeekdayHoliday",
    "easter_sunday", "us_federal_holidays",
]

_ONE_DAY = dt.timedelta(days=1)


def easter_sunday(year: int) -> dt.date:
    """Gregorian Easter Sunday (anonymous Gregorian / Meeus-Jones-Butcher algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741 - name from the published algorithm
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return dt.date(year, month, day + 1)


class HolidayRule(abc.ABC):
    """Produces the date of one named holiday for a given year (or ``None``)."""

    name: str

    @abc.abstractmethod
    def date_in(self, year: int) -> dt.date | None:
        """The holiday's date in ``year``, or ``None`` if it does not occur."""


# Days to shift a holiday falling on Saturday / Sunday, per observance policy.
_OBSERVANCE = {"none": (0, 0), "nearest": (-1, 1), "next_monday": (2, 1)}


def _observed(day: dt.date, policy: str) -> dt.date:
    if policy not in _OBSERVANCE:
        raise ConfigError(f"unknown observance policy {policy!r}; expected one of {', '.join(_OBSERVANCE)}", details={"observed": policy})
    if day.weekday() < 5:
        return day
    return day + dt.timedelta(days=_OBSERVANCE[policy][day.weekday() - 5])
