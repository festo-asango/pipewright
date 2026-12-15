"""Schedule types and the ``parse_schedule`` front door.

Three kinds of schedule share the :class:`Schedule` interface:

* :class:`CronSchedule` - a :class:`~pipewright.scheduler.cron.CronExpression`
* :class:`IntervalSchedule` - "every 15m", "every 2h starting 09:00",
  "every 30m between 09:00 and 17:00", "every day at 06:30"
* :class:`OneOffSchedule` - a single run, "once at 2025-03-01 09:00"

:func:`parse_schedule` chooses the type from free text, and
:func:`schedule_from_dict` / :meth:`Schedule.to_dict` round-trip schedules
through JSON for job stores.
"""

from __future__ import annotations

import abc
import datetime as _dt
import importlib
import re
from typing import Any, Callable, ClassVar, Iterator, Mapping

from ..core.errors import SchedulerError, TypeCoercionError
from ..core.ids import utcnow
from ..core.types import format_duration, parse_duration
from .cron import CronExpression
from .describe import describe_cron
from .tzutil import (
    UTC,
    get_timezone,
    next_instant,
    parse_moment,
    parse_time_of_day,
    previous_instant,
    to_utc,
    zone_name,
)

_DAY = _dt.timedelta(days=1)
_EPOCH = _dt.datetime(1970, 1, 1, tzinfo=UTC)


class Schedule(abc.ABC):
    """Something that can enumerate fire times."""

    kind: ClassVar[str] = ""
    timezone: _dt.tzinfo = UTC

    @abc.abstractmethod
    def next_after(self, after: _dt.datetime) -> _dt.datetime | None:
        """First fire time strictly after ``after``; ``None`` when exhausted."""

    @abc.abstractmethod
    def previous_before(self, before: _dt.datetime) -> _dt.datetime | None:
        """Last fire time strictly before ``before``; ``None`` if there is none."""

    @abc.abstractmethod
    def describe(self) -> str:
        """Human readable summary."""

    @abc.abstractmethod
    def to_dict(self) -> dict[str, Any]:
        """JSON-serialisable form understood by :func:`schedule_from_dict`."""

    def iter_after(
        self,
        after: _dt.datetime,
        *,
        until: _dt.datetime | None = None,
        limit: int | None = None,
    ) -> Iterator[_dt.datetime]:
        """Yield successive fire times after ``after`` (``<= until``)."""
        until_utc = to_utc(until, self.timezone) if until is not None else None
        produced = 0
        current = after
        while limit is None or produced < limit:
            found = self.next_after(current)
            if found is None or (until_utc is not None and to_utc(found) > until_utc):
                return
            yield found
            produced += 1
            current = found

    def between(self, start: _dt.datetime, end: _dt.datetime, *, limit: int | None = None) -> list[_dt.datetime]:
        """Fire times ``t`` with ``start < t <= end``."""
        return list(self.iter_after(start, until=end, limit=limit))

    def upcoming(self, count: int, after: _dt.datetime | None = None) -> list[_dt.datetime]:
        """The next ``count`` fire times after ``after`` (default: now)."""
        return list(self.iter_after(after if after is not None else utcnow(), limit=count))

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.describe()}>"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Schedule):
            return NotImplemented
        return self.to_dict() == other.to_dict()

    def __hash__(self) -> int:
        return hash(repr(sorted(self.to_dict().items())))


class CronSchedule(Schedule):
    """Schedule driven by a cron expression."""

    kind = "cron"

    def __init__(self, expression: str | CronExpression, *, timezone: str | _dt.tzinfo | None = None) -> None:
        if isinstance(expression, CronExpression):
            if timezone is not None and get_timezone(timezone) != expression.timezone:
                expression = CronExpression(
                    expression.source,
                    timezone=timezone,
                    in_gap=expression.in_gap,
                    in_overlap=expression.in_overlap,
                )
            self.cron = expression
        else:
            self.cron = CronExpression(expression, timezone=timezone)
        self.timezone = self.cron.timezone

    def next_after(self, after: _dt.datetime) -> _dt.datetime | None:
        try:
            return self.cron.next(after)
        except SchedulerError:
            return None

    def previous_before(self, before: _dt.datetime) -> _dt.datetime | None:
        try:
            return self.cron.previous(before)
        except SchedulerError:
            return None

    def describe(self) -> str:
        return describe_cron(self.cron)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind, **self.cron.to_dict()}


class IntervalSchedule(Schedule):
    """Fixed-period schedule.

    Three modes, chosen from the arguments:

    * **elapsed** (default): instants ``anchor + k * every``.  The anchor
      defaults to ``start`` or the Unix epoch, so ``every=15m`` fires on the
      quarter hour.  Periods measure real elapsed time, unaffected by DST.
    * **daily window**: with ``start_time`` and/or ``end_time`` and a period
      shorter than a day, each local day fires at ``start_time + k * every``
      up to ``end_time`` (inclusive; windows may cross midnight).
    * **calendar days**: a period of whole days fires at ``start_time``
      (default midnight) local time every N days, keeping the wall-clock time
      steady across DST changes.

    ``start`` and ``end`` bound the active period (both inclusive).
    """

    kind = "interval"

    def __init__(
        self,
        every: _dt.timedelta | str | float,
        *,
        start_time: _dt.time | str | None = None,
        end_time: _dt.time | str | None = None,
        anchor: _dt.datetime | str | None = None,
        start: _dt.datetime | str | None = None,
        end: _dt.datetime | str | None = None,
        timezone: str | _dt.tzinfo | None = None,
    ) -> None:
        self.timezone = get_timezone(timezone)
        self.every = _coerce_period(every)
        self.start_time = parse_time_of_day(start_time) if isinstance(start_time, str) else start_time
        self.end_time = parse_time_of_day(end_time) if isinstance(end_time, str) else end_time
        self.anchor = self._moment(anchor)
        self.start = self._moment(start)
        self.end = self._moment(end)
        if self.start is not None and self.end is not None and self.end < self.start:
            raise SchedulerError("interval schedule ends before it starts", details=self.to_dict())
        whole_days = self.every % _DAY == _dt.timedelta(0)
        if whole_days and self.end_time is not None:
            raise SchedulerError("an end time only applies to intervals shorter than a day", details=self.to_dict())
        if whole_days:
            self.mode = "calendar"
        elif self.start_time is not None or self.end_time is not None:
            self.mode = "window"
            if self.anchor is not None:
                raise SchedulerError("an anchor cannot be combined with a daily start/end time", details=self.to_dict())
        else:
            self.mode = "elapsed"

    def _moment(self, value: _dt.datetime | str | None) -> _dt.datetime | None:
        if value is None:
            return None
        if isinstance(value, str):
            return parse_moment(value, self.timezone)
        return to_utc(value, self.timezone)

    # -- fire time computation -----------------------------------------------------

    def next_after(self, after: _dt.datetime) -> _dt.datetime | None:
        after_utc = to_utc(after, self.timezone)
        if self.start is not None and after_utc < self.start:
            after_utc = self.start - _dt.timedelta(microseconds=1)
        if self.mode == "elapsed":
            anchor = self.anchor or self.start or _EPOCH
            steps = (after_utc - anchor) // self.every + 1
            found: _dt.datetime | None = anchor + steps * self.every
        else:
            found = next_instant(self._walls_from, after_utc, self.timezone)
        if found is None or (self.end is not None and found > self.end):
            return None
        return found.astimezone(self.timezone)

    def previous_before(self, before: _dt.datetime) -> _dt.datetime | None:
        before_utc = to_utc(before, self.timezone)
        if self.end is not None and before_utc > self.end:
            before_utc = self.end + _dt.timedelta(microseconds=1)
        if self.mode == "elapsed":
            anchor = self.anchor or self.start or _EPOCH
            steps = -((anchor - before_utc) // self.every) - 1
            found: _dt.datetime | None = anchor + steps * self.every
        else:
            found = previous_instant(self._walls_before, before_utc, self.timezone)
        if found is None or (self.start is not None and found < self.start):
            return None
        return found.astimezone(self.timezone)
