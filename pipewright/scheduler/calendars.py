"""Exclusion calendars, business days and calendar-aware schedules.

A :class:`Calendar` answers one question: is a given local date excluded?
Calendars compose (``weekends | holidays | freeze``) and can be attached to
any schedule with :class:`CalendarSchedule` so fire times on excluded dates
are skipped.  :class:`BusinessDayCalendar` adds business-day arithmetic.
"""

from __future__ import annotations

import abc
import datetime as _dt
from typing import Any, Iterable, Mapping

from ..core.errors import SchedulerError
from .schedules import Schedule, register_schedule_type, schedule_from_dict

_ONE_DAY = _dt.timedelta(days=1)
_SEARCH_DAYS = 3660
_WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _weekday_number(value: int | str) -> int:
    """Python weekday number (Monday = 0) from a number or a name."""
    if isinstance(value, int):
        if not 0 <= value <= 6:
            raise SchedulerError(f"weekday {value} out of range 0 (Monday) - 6 (Sunday)")
        return value
    key = value.strip().lower()[:3]
    if key not in _WEEKDAY_NAMES:
        raise SchedulerError(f"unknown weekday {value!r}")
    return _WEEKDAY_NAMES.index(key)


def _as_date(value: _dt.date | str) -> _dt.date:
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    try:
        return _dt.date.fromisoformat(value)
    except ValueError:
        raise SchedulerError(f"invalid date {value!r}; expected YYYY-MM-DD") from None


class Calendar(abc.ABC):
    """Decides which local dates are excluded from scheduling."""

    kind = ""

    def __init__(self, name: str = "") -> None:
        self.name = name or self.kind

    @abc.abstractmethod
    def is_excluded(self, day: _dt.date) -> bool:
        """True if nothing should run on ``day``."""

    @abc.abstractmethod
    def to_dict(self) -> dict[str, Any]:
        """Serialisable form understood by :func:`calendar_from_dict`."""

    def is_included(self, day: _dt.date) -> bool:
        return not self.is_excluded(day)

    def next_included(self, day: _dt.date, *, inclusive: bool = True) -> _dt.date:
        """First included date on or after ``day`` (after, if not inclusive)."""
        current = day if inclusive else day + _ONE_DAY
        for _ in range(_SEARCH_DAYS):
            if not self.is_excluded(current):
                return current
            current += _ONE_DAY
        raise SchedulerError(f"calendar {self.name!r} excludes every day for ten years after {day.isoformat()}")

    def previous_included(self, day: _dt.date, *, inclusive: bool = True) -> _dt.date:
        """Last included date on or before ``day`` (before, if not inclusive)."""
        current = day if inclusive else day - _ONE_DAY
        for _ in range(_SEARCH_DAYS):
            if not self.is_excluded(current):
                return current
            current -= _ONE_DAY
        raise SchedulerError(f"calendar {self.name!r} excludes every day for ten years before {day.isoformat()}")

    def days(self, start: _dt.date, end: _dt.date, *, excluded: bool = False) -> list[_dt.date]:
        """Included (or excluded) dates in ``[start, end]``."""
        result = []
        current = start
        while current <= end:
            if self.is_excluded(current) == excluded:
                result.append(current)
            current += _ONE_DAY
        return result

    def __or__(self, other: "Calendar") -> "CombinedCalendar":
        mine = self.calendars if isinstance(self, CombinedCalendar) else [self]
        theirs = other.calendars if isinstance(other, CombinedCalendar) else [other]
        return CombinedCalendar([*mine, *theirs])

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name!r}>"


class HolidayRule(abc.ABC):
    """Produces holiday dates for a given year."""

    def __init__(self, name: str) -> None:
        self.name = name

    @abc.abstractmethod
    def dates(self, year: int) -> list[_dt.date]: ...

    @abc.abstractmethod
    def to_dict(self) -> dict[str, Any]: ...


class FixedDateRule(HolidayRule):
    """Same month/day every year, optionally moved off weekends.

    ``observance``: ``"none"``; ``"nearest_weekday"`` (Saturday -> Friday,
    Sunday -> Monday); ``"next_monday"`` (weekend -> following Monday).
    """

    def __init__(self, month: int, day: int, name: str = "", *, observance: str = "none") -> None:
        super().__init__(name or f"{month:02d}-{day:02d}")
        if observance not in ("none", "nearest_weekday", "next_monday"):
            raise SchedulerError(f"unknown observance {observance!r}")
        _dt.date(2000, month, day)  # validates month/day, allowing 29 February
        self.month, self.day, self.observance = month, day, observance

    def dates(self, year: int) -> list[_dt.date]:
        try:
            actual = _dt.date(year, self.month, self.day)
        except ValueError:
            return []
        weekday = actual.weekday()
        if self.observance == "nearest_weekday" and weekday >= 5:
            actual += _dt.timedelta(days=-1 if weekday == 5 else 1)
        elif self.observance == "next_monday" and weekday >= 5:
            actual += _dt.timedelta(days=7 - weekday)
        return [actual]

    def to_dict(self) -> dict[str, Any]:
        return {"rule": "fixed", "month": self.month, "day": self.day, "name": self.name, "observance": self.observance}


class NthWeekdayRule(HolidayRule):
    """The n-th weekday of a month (``n = -1`` for the last one)."""

    def __init__(self, month: int, weekday: int | str, n: int, name: str = "") -> None:
        if not 1 <= month <= 12:
            raise SchedulerError(f"month {month} out of range 1-12")
        if n == 0 or not -5 <= n <= 5:
            raise SchedulerError(f"occurrence {n} must be 1..5 or -1..-5")
        self.month, self.weekday, self.n = month, _weekday_number(weekday), n
        super().__init__(name or f"{n} {_WEEKDAY_NAMES[self.weekday]} of month {month}")

    def dates(self, year: int) -> list[_dt.date]:
        if self.n > 0:
            first = _dt.date(year, self.month, 1)
            day = first + _dt.timedelta(days=(self.weekday - first.weekday()) % 7 + 7 * (self.n - 1))
        else:
            following = _dt.date(year + (self.month == 12), self.month % 12 + 1, 1)
            last = following - _ONE_DAY
            day = last - _dt.timedelta(days=(last.weekday() - self.weekday) % 7 + 7 * (-self.n - 1))
        return [day] if day.month == self.month else []

    def to_dict(self) -> dict[str, Any]:
        return {"rule": "nth_weekday", "month": self.month, "weekday": self.weekday, "n": self.n, "name": self.name}


def easter_sunday(year: int) -> _dt.date:
    """Western (Gregorian) Easter Sunday, anonymous Gregorian algorithm."""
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
    return _dt.date(year, month, day + 1)


class EasterRule(HolidayRule):
    """A date relative to Western Easter Sunday (``offset=-2`` is Good Friday)."""

    def __init__(self, offset: int = 0, name: str = "") -> None:
        super().__init__(name or f"easter{offset:+d}")
        self.offset = offset

    def dates(self, year: int) -> list[_dt.date]:
        return [easter_sunday(year) + _dt.timedelta(days=self.offset)]

    def to_dict(self) -> dict[str, Any]:
        return {"rule": "easter", "offset": self.offset, "name": self.name}


def rule_from_dict(data: Mapping[str, Any]) -> HolidayRule:
    kind = data.get("rule")
    if kind == "fixed":
        return FixedDateRule(data["month"], data["day"], data.get("name", ""), observance=data.get("observance", "none"))
    if kind == "nth_weekday":
        return NthWeekdayRule(data["month"], data["weekday"], data["n"], data.get("name", ""))
    if kind == "easter":
        return EasterRule(data.get("offset", 0), data.get("name", ""))
    raise SchedulerError(f"unknown holiday rule {kind!r}; expected fixed, nth_weekday or easter")


class HolidayCalendar(Calendar):
    """Explicit holiday dates plus yearly rules."""

    kind = "holidays"

    def __init__(
        self,
        name: str = "holidays",
        dates: Mapping[_dt.date | str, str] | Iterable[_dt.date | str] = (),
        rules: Iterable[HolidayRule] = (),
    ) -> None:
        super().__init__(name)
        self._dates: dict[_dt.date, str] = {}
        self._rules: list[HolidayRule] = list(rules)
        self._year_cache: dict[int, dict[_dt.date, str]] = {}
        items = dates.items() if isinstance(dates, Mapping) else ((d, "") for d in dates)
        for day, label in items:
            self.add(day, label)

    def add(self, day: _dt.date | str, name: str = "") -> None:
        self._dates[_as_date(day)] = name or "holiday"
        self._year_cache.clear()

    def add_rule(self, rule: HolidayRule) -> None:
        self._rules.append(rule)
        self._year_cache.clear()

    def holidays(self, year: int) -> dict[_dt.date, str]:
        """All holidays falling in ``year``, sorted by date."""
        cached = self._year_cache.get(year)
        if cached is None:
            found = {d: n for d, n in self._dates.items() if d.year == year}
            for candidate_year in (year - 1, year, year + 1):  # observance can cross a year boundary
                for rule in self._rules:
                    for day in rule.dates(candidate_year):
                        if day.year == year:
                            found.setdefault(day, rule.name)
            cached = dict(sorted(found.items()))
            self._year_cache[year] = cached
        return cached

    def is_excluded(self, day: _dt.date) -> bool:
        return day in self.holidays(day.year)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.kind,
            "name": self.name,
            "dates": {d.isoformat(): n for d, n in sorted(self._dates.items())},
            "rules": [rule.to_dict() for rule in self._rules],
        }


class WeekendCalendar(Calendar):
    """Excludes fixed weekdays (Saturday and Sunday by default)."""

    kind = "weekends"

    def __init__(self, weekend: Iterable[int | str] = (5, 6), name: str = "weekends") -> None:
        super().__init__(name)
        self.weekend = frozenset(_weekday_number(d) for d in weekend)
        if len(self.weekend) == 7:
            raise SchedulerError("a weekend calendar cannot exclude all seven weekdays")

    def is_excluded(self, day: _dt.date) -> bool:
        return day.weekday() in self.weekend

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind, "name": self.name, "weekend": sorted(self.weekend)}


class DateRangeCalendar(Calendar):
    """Excludes inclusive date ranges, e.g. change-freeze periods."""

    kind = "ranges"

    def __init__(self, ranges: Iterable[tuple[_dt.date | str, _dt.date | str]] = (), name: str = "blackout") -> None:
        super().__init__(name)
        self.ranges: list[tuple[_dt.date, _dt.date]] = []
        for start, end in ranges:
            self.add_range(start, end)

    def add_range(self, start: _dt.date | str, end: _dt.date | str) -> None:
        first, last = _as_date(start), _as_date(end)
        if last < first:
            raise SchedulerError(f"range end {last} is before its start {first}")
        self.ranges.append((first, last))
        self.ranges.sort()

    def is_excluded(self, day: _dt.date) -> bool:
        return any(first <= day <= last for first, last in self.ranges)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind, "name": self.name, "ranges": [[a.isoformat(), b.isoformat()] for a, b in self.ranges]}


class CombinedCalendar(Calendar):
    """Excludes a date when any member calendar excludes it."""

    kind = "combined"

    def __init__(self, calendars: Iterable[Calendar], name: str = "combined") -> None:
        super().__init__(name)
        self.calendars = list(calendars)

    def is_excluded(self, day: _dt.date) -> bool:
        return any(calendar.is_excluded(day) for calendar in self.calendars)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind, "name": self.name, "calendars": [c.to_dict() for c in self.calendars]}


class BusinessDayCalendar(Calendar):
    """Weekdays that are not holidays, with business-day arithmetic."""

    kind = "business_days"

    def __init__(
        self,
        holidays: Calendar | None = None,
        *,
        weekend: Iterable[int | str] = (5, 6),
        name: str = "business days",
    ) -> None:
        super().__init__(name)
        self.weekends = WeekendCalendar(weekend)
        self.holidays = holidays

    def is_excluded(self, day: _dt.date) -> bool:
        return self.weekends.is_excluded(day) or (self.holidays is not None and self.holidays.is_excluded(day))

    def is_business_day(self, day: _dt.date) -> bool:
        return not self.is_excluded(day)

    def add_business_days(self, day: _dt.date, count: int) -> _dt.date:
        """Move ``count`` business days from ``day`` (negative moves back)."""
        step = _ONE_DAY if count >= 0 else -_ONE_DAY
        current = day
        remaining = abs(count)
        while remaining:
            current += step
            if self.is_business_day(current):
                remaining -= 1
        return current

    def business_days_between(self, start: _dt.date, end: _dt.date) -> int:
        """Business days in ``[start, end)`` (negative if ``end < start``)."""
        if end < start:
            return -self.business_days_between(end, start)
        return len(self.days(start, end - _ONE_DAY)) if end > start else 0

    def nth_business_day(self, year: int, month: int, n: int) -> _dt.date | None:
        """The n-th business day of a month; ``n = -1`` is the last one."""
        if n == 0:
            raise SchedulerError("business day number must not be zero")
        first = _dt.date(year, month, 1)
        last = _dt.date(year + (month == 12), month % 12 + 1, 1) - _ONE_DAY
        days = self.days(first, last)
        index = n - 1 if n > 0 else n
        return days[index] if -len(days) <= index < len(days) else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.kind,
            "name": self.name,
            "weekend": sorted(self.weekends.weekend),
            "holidays": self.holidays.to_dict() if self.holidays is not None else None,
        }


def calendar_from_dict(data: Mapping[str, Any]) -> Calendar:
    """Rebuild a calendar from :meth:`Calendar.to_dict` output."""
    kind = data.get("type")
    name = data.get("name", "")
    if kind == "holidays":
        return HolidayCalendar(name or "holidays", data.get("dates", {}), [rule_from_dict(r) for r in data.get("rules", [])])
    if kind == "weekends":
        return WeekendCalendar(data.get("weekend", (5, 6)), name or "weekends")
    if kind == "ranges":
        return DateRangeCalendar([tuple(r) for r in data.get("ranges", [])], name or "blackout")
    if kind == "combined":
        return CombinedCalendar([calendar_from_dict(c) for c in data.get("calendars", [])], name or "combined")
    if kind == "business_days":
        holidays = data.get("holidays")
        return BusinessDayCalendar(
            calendar_from_dict(holidays) if holidays else None,
            weekend=data.get("weekend", (5, 6)),
            name=name or "business days",
        )
    raise SchedulerError(f"unknown calendar type {kind!r}")


class CalendarSchedule(Schedule):
    """Wraps a schedule and drops fire times on excluded local dates."""

    kind = "calendar"

    def __init__(self, schedule: Schedule, calendar: Calendar, *, max_skips: int = 10_000) -> None:
        self.schedule = schedule
        self.calendar = calendar
        self.timezone = schedule.timezone
        self.max_skips = max_skips

    def _allowed(self, moment: _dt.datetime) -> bool:
        return self.calendar.is_included(moment.astimezone(self.timezone).date())

    def next_after(self, after: _dt.datetime) -> _dt.datetime | None:
        current: _dt.datetime | None = after
        for _ in range(self.max_skips):
            current = self.schedule.next_after(current)  # type: ignore[arg-type]
            if current is None or self._allowed(current):
                return current
        return None

    def previous_before(self, before: _dt.datetime) -> _dt.datetime | None:
        current: _dt.datetime | None = before
        for _ in range(self.max_skips):
            current = self.schedule.previous_before(current)  # type: ignore[arg-type]
            if current is None or self._allowed(current):
                return current
        return None

    def describe(self) -> str:
        return f"{self.schedule.describe()}, except dates excluded by {self.calendar.name}"

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind, "schedule": self.schedule.to_dict(), "calendar": self.calendar.to_dict()}


def _calendar_schedule_from_dict(data: Mapping[str, Any]) -> Schedule:
    return CalendarSchedule(schedule_from_dict(data["schedule"]), calendar_from_dict(data["calendar"]))


register_schedule_type(CalendarSchedule.kind, _calendar_schedule_from_dict)
