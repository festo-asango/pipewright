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


@dataclasses.dataclass(frozen=True)
class FixedHoliday(HolidayRule):
    """Same month and day every year; ``since``/``until`` limit the years in which it exists.

    ``observed`` moves it off weekends: ``"none"``, ``"nearest"`` (Saturday
    to Friday, Sunday to Monday: US rule) or ``"next_monday"`` (UK rule).
    """

    name: str
    month: int
    day: int
    observed: str = "none"
    since: int | None = None
    until: int | None = None

    def __post_init__(self) -> None:
        try:
            dt.date(2000, self.month, self.day)
        except ValueError as exc:
            raise ConfigError(f"invalid fixed holiday date for {self.name!r}: {exc}") from None
        _observed(dt.date(2000, 1, 1), self.observed)

    def date_in(self, year: int) -> dt.date | None:
        if (self.since is not None and year < self.since) or (self.until is not None and year > self.until):
            return None
        if self.month == 2 and self.day == 29 and not calendar.isleap(year):
            return None
        return _observed(dt.date(year, self.month, self.day), self.observed)


@dataclasses.dataclass(frozen=True)
class NthWeekdayHoliday(HolidayRule):
    """The ``n``-th ``weekday`` (0 = Monday) of ``month``; ``n = -1`` means the last one."""

    name: str
    month: int
    weekday: int
    n: int

    def __post_init__(self) -> None:
        if not 1 <= self.month <= 12 or not 0 <= self.weekday <= 6 or self.n == 0 or not -5 <= self.n <= 5:
            raise ConfigError(f"invalid weekday rule for {self.name!r}", details={"month": self.month, "weekday": self.weekday, "n": self.n})

    def date_in(self, year: int) -> dt.date | None:
        if self.n > 0:
            first = dt.date(year, self.month, 1)
            offset = (self.weekday - first.weekday()) % 7
            day = first + dt.timedelta(days=offset + 7 * (self.n - 1))
        else:
            last = add_months(dt.date(year, self.month, 1), 1) - _ONE_DAY
            offset = (last.weekday() - self.weekday) % 7
            day = last - dt.timedelta(days=offset + 7 * (-self.n - 1))
        return day if day.month == self.month else None


@dataclasses.dataclass(frozen=True)
class EasterHoliday(HolidayRule):
    """A holiday ``offset`` days from Easter Sunday (Good Friday is ``-2``, Easter Monday ``1``)."""

    name: str
    offset: int = 0

    def date_in(self, year: int) -> dt.date | None:
        return easter_sunday(year) + dt.timedelta(days=self.offset)


class HolidayCalendar:
    """A set of holiday rules plus one-off dates; holidays are computed per year and cached."""

    def __init__(self, rules: Iterable[HolidayRule] = (), dates: Iterable[dt.date | str] = (), *, name: str = "") -> None:
        self.name = name
        self._rules: list[HolidayRule] = list(rules)
        self._extra: dict[dt.date, str] = {as_date(d): "holiday" for d in dates}
        self._cache: dict[int, dict[dt.date, str]] = {}
        self._lock = threading.Lock()

    def holidays(self, year: int) -> dict[dt.date, str]:
        """Mapping of holiday dates to names for ``year``, sorted by date.

        Observed dates may fall in an adjacent year (New Year's Day on a
        Saturday is observed on Friday December 31st), so neighbouring
        years' rules are evaluated as well.
        """
        with self._lock:
            cached = self._cache.get(year)
            if cached is not None:
                return dict(cached)
            found: dict[dt.date, str] = {}
            for rule in self._rules:
                for candidate_year in (year - 1, year, year + 1):
                    day = rule.date_in(candidate_year)
                    if day is not None and day.year == year:
                        found.setdefault(day, rule.name)
            for day, label in self._extra.items():
                if day.year == year:
                    found.setdefault(day, label)
            result = dict(sorted(found.items()))
            self._cache[year] = result
            return dict(result)

    def is_holiday(self, day: dt.date) -> bool:
        """True if ``day`` (or the date part of a datetime) is a holiday."""
        day = as_date(day)
        return day in self.holidays(day.year)

    def between(self, start: dt.date, end: dt.date) -> list[tuple[dt.date, str]]:
        """Holidays in the inclusive range ``[start, end]``."""
        start, end = as_date(start), as_date(end)
        found = []
        for year in range(start.year, end.year + 1):
            found.extend((d, n) for d, n in self.holidays(year).items() if start <= d <= end)
        return found


def us_federal_holidays() -> HolidayCalendar:
    """United States federal holidays with the Saturday/Sunday observance rule."""
    return HolidayCalendar(
        [
            FixedHoliday("New Year's Day", 1, 1, observed="nearest"),
            NthWeekdayHoliday("Martin Luther King Jr. Day", 1, 0, 3),
            NthWeekdayHoliday("Washington's Birthday", 2, 0, 3),
            NthWeekdayHoliday("Memorial Day", 5, 0, -1),
            FixedHoliday("Juneteenth", 6, 19, observed="nearest", since=2021),
            FixedHoliday("Independence Day", 7, 4, observed="nearest"),
            NthWeekdayHoliday("Labor Day", 9, 0, 1),
            NthWeekdayHoliday("Columbus Day", 10, 0, 2),
            FixedHoliday("Veterans Day", 11, 11, observed="nearest"),
            NthWeekdayHoliday("Thanksgiving Day", 11, 3, 4),
            FixedHoliday("Christmas Day", 12, 25, observed="nearest"),
        ],
        name="us_federal",
    )


class BusinessCalendar:
    """Weekends plus holidays define which days are business days.

    ``weekend`` lists weekday numbers (0 = Monday); the default is Saturday
    and Sunday.  ``holidays`` may be a :class:`HolidayCalendar` or an
    iterable of dates.
    """

    def __init__(self, *, weekend: Iterable[int] = (5, 6), holidays: HolidayCalendar | Iterable[dt.date | str] | None = None) -> None:
        self.weekend = frozenset(weekend)
        if len(self.weekend) >= 7 or any(not 0 <= d <= 6 for d in self.weekend):
            raise ConfigError("weekend must name between 0 and 6 distinct weekdays (0-6)", details={"weekend": sorted(self.weekend)})
        self.holidays = holidays if isinstance(holidays, HolidayCalendar) else HolidayCalendar(dates=holidays or ())

    def is_business_day(self, day: dt.date) -> bool:
        """True when ``day`` is neither a weekend day nor a holiday."""
        day = as_date(day)
        return day.weekday() not in self.weekend and not self.holidays.is_holiday(day)

    def next_business_day(self, day: dt.date, *, inclusive: bool = False) -> dt.date:
        """First business day after ``day`` (or on it, with ``inclusive``)."""
        current = as_date(day) if inclusive else as_date(day) + _ONE_DAY
        while not self.is_business_day(current):
            current += _ONE_DAY
        return current

    def previous_business_day(self, day: dt.date, *, inclusive: bool = False) -> dt.date:
        """Last business day before ``day`` (or on it, with ``inclusive``)."""
        current = as_date(day) if inclusive else as_date(day) - _ONE_DAY
        while not self.is_business_day(current):
            current -= _ONE_DAY
        return current

    def add_business_days(self, day: dt.date, n: int) -> dt.date:
        """Move ``n`` business days forward (or back for negative ``n``).

        Starting on a non-business day, the first step lands on the nearest
        business day in the direction of travel; ``n = 0`` rolls a
        non-business day forward.
        """
        current = as_date(day)
        if n == 0:
            return self.next_business_day(current, inclusive=True)
        step = _ONE_DAY if n > 0 else -_ONE_DAY
        remaining = abs(n)
        while remaining:
            current += step
            if self.is_business_day(current):
                remaining -= 1
        return current

    def business_days_between(self, start: dt.date, end: dt.date) -> int:
        """Business days in the half-open interval ``[start, end)``; negative if ``end < start``."""
        start, end = as_date(start), as_date(end)
        if end < start:
            return -self.business_days_between(end, start)
        total_days = (end - start).days
        full_weeks, remainder = divmod(total_days, 7)
        count = full_weeks * (7 - len(self.weekend))
        for offset in range(remainder):
            if (start + dt.timedelta(days=full_weeks * 7 + offset)).weekday() not in self.weekend:
                count += 1
        if total_days:
            for holiday, _ in self.holidays.between(start, end - _ONE_DAY):
                if holiday.weekday() not in self.weekend:
                    count -= 1
        return count

    def business_days(self, start: dt.date, end: dt.date) -> Iterator[dt.date]:
        """Iterate over the business days in the inclusive range ``[start, end]``."""
        current, end = as_date(start), as_date(end)
        while current <= end:
            if self.is_business_day(current):
                yield current
            current += _ONE_DAY
