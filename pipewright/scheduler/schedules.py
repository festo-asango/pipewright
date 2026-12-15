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
