"""Cron expressions with time zone aware next/previous fire time search.

:class:`CronExpression` accepts the classic five field syntax
(``minute hour day-of-month month day-of-week``), a six field variant with a
leading seconds field, and the ``@yearly``/``@monthly``/``@weekly``/
``@daily``/``@hourly`` macros.  Field syntax is documented in
:mod:`pipewright.scheduler.cron_fields`.

Day matching follows Vixie cron: when both day fields are restricted and
neither starts with ``*`` or ``?`` a day matches if *either* field matches;
otherwise both must match.

Daylight saving time
--------------------
Fire times are searched in wall-clock time of the expression's time zone and
then mapped to instants.  Like cronie, expressions that fire at specific
times of day behave differently from periodic ones (a ``*`` or ``*/n`` in the
minute or hour field):

* a specific time that falls into a DST gap fires once, at the end of the
  gap; a periodic time in the gap is skipped (the next period covers it);
* a specific time inside a repeated hour fires once, on its first
  occurrence; a periodic time fires on both occurrences.

Both policies can be overridden with ``in_gap`` and ``in_overlap``.
"""

from __future__ import annotations

import bisect
import datetime as _dt
from typing import Any, Iterator

from ..core.errors import SchedulerError, suggest
from ..core.ids import utcnow
from . import cron_fields as cf
from .tzutil import UTC, get_timezone, local_wall, next_instant, previous_instant, to_utc, zone_name

MACROS: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

_SEARCH_YEARS = 400
_ONE_SECOND = _dt.timedelta(seconds=1)
_FEBRUARY_MAX = 29


class CronExpression:
    """A parsed cron expression bound to a time zone.

    >>> expr = CronExpression("0 9 * * mon-fri", timezone="Europe/Berlin")
    >>> expr.next(datetime(2024, 3, 1, 12, tzinfo=UTC))  # doctest: +SKIP
    """

    def __init__(
        self,
        expression: str,
        *,
        timezone: str | _dt.tzinfo | None = None,
        in_gap: str | None = None,
        in_overlap: str | None = None,
    ) -> None:
        if not isinstance(expression, str):
            raise SchedulerError(f"cron expression must be a string, got {type(expression).__name__}")
        self.source = expression
        self.timezone = get_timezone(timezone)
        text = expression.strip()
        self.macro: str | None = None
        if text.startswith("@"):
            text = self._expand_macro(text)
        parts = text.split()
        if len(parts) == 5:
            parts.insert(0, "0")
            self.has_seconds = False
        elif len(parts) == 6:
            self.has_seconds = True
        else:
            raise SchedulerError(
                f"cron expression {expression!r} has {len(parts)} field(s); expected 5 "
                "(minute hour day month weekday) or 6 (with leading seconds)",
                details={"expression": expression},
            )
        try:
            self.seconds = cf.parse_field(parts[0], cf.SECOND)
            self.minutes = cf.parse_field(parts[1], cf.MINUTE)
            self.hours = cf.parse_field(parts[2], cf.HOUR)
            self.days = cf.parse_field(parts[3], cf.DAY_OF_MONTH)
            self.months = cf.parse_field(parts[4], cf.MONTH)
            self.weekdays = cf.parse_field(parts[5], cf.DAY_OF_WEEK)
        except SchedulerError as exc:
            raise exc.with_details(expression=expression)
        self._days_or = not (self.days.text.startswith(("*", "?")) or self.weekdays.text.startswith(("*", "?")))
        periodic = self._is_periodic(self.minutes) or self._is_periodic(self.hours)
        self.in_gap = in_gap or ("skip" if periodic else "shift")
        self.in_overlap = in_overlap or ("both" if periodic else "first")
        if self.in_gap not in ("skip", "shift"):
            raise SchedulerError(f"unknown gap policy {self.in_gap!r}; expected 'shift' or 'skip'")
        if self.in_overlap not in ("first", "last", "both"):
            raise SchedulerError(f"unknown overlap policy {self.in_overlap!r}; expected 'first', 'last' or 'both'")
        self._day_cache: dict[tuple[int, int], tuple[int, ...]] = {}
        self._check_satisfiable()

    def _expand_macro(self, text: str) -> str:
        key = text.lower()
        if key in MACROS:
            self.macro = key
            return MACROS[key]
        if key == "@reboot":
            raise SchedulerError("@reboot is not a time based schedule and is not supported", details={"expression": text})
        hint = suggest(key, list(MACROS))
        message = f"unknown cron macro {text!r}"
        if hint:
            message += f"; did you mean {hint!r}?"
        raise SchedulerError(message, details={"expression": text, "macros": sorted(MACROS)})

    @staticmethod
    def _is_periodic(field: cf.CronField) -> bool:
        return any(item.kind == "any" for item in field.items)

    def _check_satisfiable(self) -> None:
        """Reject expressions whose day/month combination can never occur."""
        if self.days.specials or self.days.text.startswith(("*", "?")):
            return
        if self._days_or and not self.weekdays.text.startswith(("*", "?")):
            return
        for month in self.months.sorted_values:
            limit = _FEBRUARY_MAX if month == 2 else cf.last_day_of_month(2001, month)
            if any(day <= limit for day in self.days.values):
                return
        month_names = ", ".join(_MONTH_TITLES[m - 1] for m in self.months.sorted_values)
        raise SchedulerError(
            f"cron expression {self.source!r} can never fire: day(s) {self.days.text} do not occur in {month_names}",
            details={"expression": self.source},
        )

    # -- identity ---------------------------------------------------------------

    @property
    def expression(self) -> str:
        """Canonical text (macros expanded, five fields when seconds are unused)."""
        fields = [self.minutes, self.hours, self.days, self.months, self.weekdays]
        if self.has_seconds:
            fields.insert(0, self.seconds)
        return " ".join(f.text for f in fields)

    def __repr__(self) -> str:
        return f"CronExpression({self.expression!r}, timezone={zone_name(self.timezone)!r})"

    def __str__(self) -> str:
        return self.macro or self.expression

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, CronExpression):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def _key(self) -> tuple[Any, ...]:
        return (
            self.seconds.values,
            self.minutes.values,
            self.hours.values,
            self.days.text,
            self.months.values,
            self.weekdays.text,
            zone_name(self.timezone),
            self.in_gap,
            self.in_overlap,
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"expression": str(self), "timezone": zone_name(self.timezone)}
        if self.in_gap != ("skip" if self._periodic else "shift"):
            data["in_gap"] = self.in_gap
        if self.in_overlap != ("both" if self._periodic else "first"):
            data["in_overlap"] = self.in_overlap
        return data

    @property
    def _periodic(self) -> bool:
        return self._is_periodic(self.minutes) or self._is_periodic(self.hours)

    @classmethod
    def validate(cls, expression: str) -> str | None:
        """Return an error message for an invalid expression, else ``None``."""
        try:
            cls(expression)
        except SchedulerError as exc:
            return exc.message
        return None

    # -- matching -----------------------------------------------------------------

    def _month_days(self, year: int, month: int) -> tuple[int, ...]:
        key = (year, month)
        cached = self._day_cache.get(key)
        if cached is not None:
            return cached
        dom = cf.day_of_month_days(self.days, year, month)
        dow = cf.day_of_week_days(self.weekdays, year, month)
        selected = dom | dow if self._days_or else dom & dow
        result = tuple(sorted(selected))
        if len(self._day_cache) > 2048:
            self._day_cache.clear()
        self._day_cache[key] = result
        return result

    def matches_wall(self, wall: _dt.datetime) -> bool:
        """True if the naive wall-clock time matches every field."""
        return (
            wall.second in self.seconds
            and wall.minute in self.minutes
            and wall.hour in self.hours
            and wall.month in self.months
            and wall.day in self._month_days(wall.year, wall.month)
        )

    def matches(self, moment: _dt.datetime) -> bool:
        """True if ``moment`` (aware, or naive local time) is a fire time."""
        if moment.tzinfo is None:
            wall = moment
        else:
            wall, _ = local_wall(moment, self.timezone)
        return wall.microsecond == 0 and self.matches_wall(wall)

    # -- wall clock search ----------------------------------------------------------

    def _next_wall(self, start: _dt.datetime) -> _dt.datetime | None:
        """Smallest matching naive wall time ``>= start``."""
        year, month, day = start.year, start.month, start.day
        hour, minute, second = start.hour, start.minute, start.second
        limit = year + _SEARCH_YEARS
        while year <= limit:
            if month > 12:
                year, month, day, hour, minute, second = year + 1, 1, 1, 0, 0, 0
                continue
            found_month = self.months.next_value(month)
            if found_month is None:
                year, month, day, hour, minute, second = year + 1, 1, 1, 0, 0, 0
                continue
            if found_month != month:
                month, day, hour, minute, second = found_month, 1, 0, 0, 0
            days = self._month_days(year, month)
            index = bisect.bisect_left(days, day)
            if index == len(days):
                month, day, hour, minute, second = month + 1, 1, 0, 0, 0
                continue
            if days[index] != day:
                day, hour, minute, second = days[index], 0, 0, 0
            found_hour = self.hours.next_value(hour)
            if found_hour is None:
                day, hour, minute, second = day + 1, 0, 0, 0
                continue
            if found_hour != hour:
                hour, minute, second = found_hour, 0, 0
            found_minute = self.minutes.next_value(minute)
            if found_minute is None:
                hour, minute, second = hour + 1, 0, 0
                continue
            if found_minute != minute:
                minute, second = found_minute, 0
            found_second = self.seconds.next_value(second)
            if found_second is None:
                minute, second = minute + 1, 0
                continue
            return _dt.datetime(year, month, day, hour, minute, found_second)
        return None

    def _previous_wall(self, start: _dt.datetime) -> _dt.datetime | None:
        """Largest matching naive wall time ``<= start``."""
        year, month, day = start.year, start.month, start.day
        hour, minute, second = start.hour, start.minute, start.second
        limit = year - _SEARCH_YEARS
        while year >= limit:
            if month < 1:
                year, month, day, hour, minute, second = year - 1, 12, 31, 23, 59, 59
                continue
            found_month = self.months.previous_value(month)
            if found_month is None:
                year, month, day, hour, minute, second = year - 1, 12, 31, 23, 59, 59
                continue
            if found_month != month:
                month, day, hour, minute, second = found_month, 31, 23, 59, 59
            days = self._month_days(year, month)
            index = bisect.bisect_right(days, day) - 1
            if index < 0:
                month, day, hour, minute, second = month - 1, 31, 23, 59, 59
                continue
            if days[index] != day:
                day, hour, minute, second = days[index], 23, 59, 59
            found_hour = self.hours.previous_value(hour)
            if found_hour is None:
                day, hour, minute, second = day - 1, 23, 59, 59
                continue
            if found_hour != hour:
                hour, minute, second = found_hour, 59, 59
            found_minute = self.minutes.previous_value(minute)
            if found_minute is None:
                hour, minute, second = hour - 1, 59, 59
                continue
            if found_minute != minute:
                minute, second = found_minute, 59
            found_second = self.seconds.previous_value(second)
            if found_second is None:
                minute, second = minute - 1, 59
                continue
            return _dt.datetime(year, month, day, hour, minute, found_second)
        return None

    def _walls_from(self, cursor: _dt.datetime) -> Iterator[_dt.datetime]:
        while True:
            wall = self._next_wall(cursor)
            if wall is None:
                return
            yield wall
            cursor = wall + _ONE_SECOND

    def _walls_before(self, cursor: _dt.datetime) -> Iterator[_dt.datetime]:
        while True:
            wall = self._previous_wall(cursor)
            if wall is None:
                return
            yield wall
            cursor = wall - _ONE_SECOND

    # -- instants ---------------------------------------------------------------------

    def next(self, after: _dt.datetime | None = None) -> _dt.datetime:
        """First fire time strictly after ``after`` (default: now).

        ``after`` may be aware (any zone) or naive (wall time in the
        expression's zone).  The result is aware, in the expression's zone.
        """
        after = after if after is not None else utcnow()
        found = next_instant(self._walls_from, after, self.timezone, in_gap=self.in_gap, in_overlap=self.in_overlap)
        if found is None:
            raise SchedulerError(
                f"cron expression {self.source!r} has no fire time after {to_utc(after, self.timezone).isoformat()}",
                details={"expression": self.source},
            )
        return found.astimezone(self.timezone)

    def previous(self, before: _dt.datetime | None = None) -> _dt.datetime:
        """Last fire time strictly before ``before`` (default: now)."""
        before = before if before is not None else utcnow()
        found = previous_instant(
            self._walls_before, before, self.timezone, in_gap=self.in_gap, in_overlap=self.in_overlap
        )
        if found is None:
            raise SchedulerError(
                f"cron expression {self.source!r} has no fire time before {to_utc(before, self.timezone).isoformat()}",
                details={"expression": self.source},
            )
        return found.astimezone(self.timezone)

    def iter(self, start: _dt.datetime | None = None, *, reverse: bool = False) -> Iterator[_dt.datetime]:
        """Yield fire times after ``start`` (or before it with ``reverse``)."""
        current = start if start is not None else utcnow()
        step = self.previous if reverse else self.next
        while True:
            current = step(current)
            yield current

    def next_n(self, count: int, after: _dt.datetime | None = None) -> list[_dt.datetime]:
        """The next ``count`` fire times after ``after``."""
        if count < 0:
            raise SchedulerError(f"count must not be negative, got {count}")
        result: list[_dt.datetime] = []
        iterator = self.iter(after)
        while len(result) < count:
            result.append(next(iterator))
        return result

    def between(self, start: _dt.datetime, end: _dt.datetime, *, limit: int | None = None) -> list[_dt.datetime]:
        """Fire times ``t`` with ``start < t <= end`` (at most ``limit``)."""
        end_utc = to_utc(end, self.timezone)
        result: list[_dt.datetime] = []
        for moment in self.iter(start):
            if moment.astimezone(UTC) > end_utc:
                break
            result.append(moment)
            if limit is not None and len(result) >= limit:
                break
        return result


_MONTH_TITLES = tuple(name.title() for name in cf.MONTH_NAMES)

