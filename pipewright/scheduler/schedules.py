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

    def _anchor_date(self) -> _dt.date:
        reference = self.anchor or self.start
        return reference.astimezone(self.timezone).date() if reference is not None else _EPOCH.date()

    def _calendar_wall(self, index: int) -> _dt.datetime:
        day = self._anchor_date() + index * _dt.timedelta(days=self.every.days)
        return _dt.datetime.combine(day, self.start_time or _dt.time(0))

    def _calendar_index(self, wall: _dt.datetime) -> int:
        """Index of the last calendar wall ``<= wall``."""
        index = (wall.date() - self._anchor_date()).days // self.every.days
        if self._calendar_wall(index) > wall:
            index -= 1
        return index

    def _window(self, day: _dt.date) -> tuple[_dt.datetime, _dt.datetime]:
        first = _dt.datetime.combine(day, self.start_time or _dt.time(0))
        last_time = self.end_time or _dt.time(23, 59, 59)
        last_day = day + _DAY if self.end_time is not None and last_time <= first.time() else day
        return first, _dt.datetime.combine(last_day, last_time)

    def _walls_from(self, cursor: _dt.datetime) -> Iterator[_dt.datetime]:
        if self.mode == "calendar":
            index = self._calendar_index(cursor)
            if self._calendar_wall(index) < cursor:
                index += 1
            while True:
                yield self._calendar_wall(index)
                index += 1
        day = cursor.date() - _DAY
        while True:
            first, last = self._window(day)
            steps = max(0, -((first - cursor) // self.every))
            wall = first + steps * self.every
            while wall <= last:
                yield wall
                wall += self.every
            day += _DAY

    def _walls_before(self, cursor: _dt.datetime) -> Iterator[_dt.datetime]:
        if self.mode == "calendar":
            index = self._calendar_index(cursor)
            while True:
                yield self._calendar_wall(index)
                index -= 1
        day = cursor.date()
        while True:
            first, last = self._window(day)
            limit = min(cursor, last)
            if limit >= first:
                wall = first + ((limit - first) // self.every) * self.every
                while wall >= first:
                    yield wall
                    wall -= self.every
            day -= _DAY

    # -- presentation ----------------------------------------------------------------

    def describe(self) -> str:
        text = f"every {format_duration(self.every)}"
        if self.mode == "calendar" and self.start_time is not None:
            text += f" at {self.start_time.isoformat(timespec='minutes')}"
        elif self.mode == "window":
            if self.end_time is not None:
                start = (self.start_time or _dt.time(0)).isoformat(timespec="minutes")
                text += f" between {start} and {self.end_time.isoformat(timespec='minutes')}"
            elif self.start_time is not None:
                text += f" starting {self.start_time.isoformat(timespec='minutes')} each day"
        elif self.anchor is not None:
            text += f" from {self.anchor.astimezone(self.timezone).isoformat()}"
        if self.start is not None:
            text += f", starting {self.start.astimezone(self.timezone).isoformat()}"
        if self.end is not None:
            text += f", until {self.end.astimezone(self.timezone).isoformat()}"
        if zone_name(self.timezone) != "UTC" and self.mode != "elapsed":
            text += f" ({zone_name(self.timezone)})"
        return text

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "type": self.kind,
            "every": self.every.total_seconds(),
            "timezone": zone_name(self.timezone),
        }
        for key in ("start_time", "end_time"):
            value = getattr(self, key, None)
            if value is not None:
                data[key] = value.isoformat()
        for key in ("anchor", "start", "end"):
            value = getattr(self, key, None)
            if value is not None:
                data[key] = value.isoformat()
        return data


class OneOffSchedule(Schedule):
    """Fires exactly once, at ``run_at``."""

    kind = "once"

    def __init__(self, run_at: _dt.datetime | str, *, timezone: str | _dt.tzinfo | None = None) -> None:
        self.timezone = get_timezone(timezone)
        self.run_at = parse_moment(run_at, self.timezone) if isinstance(run_at, str) else to_utc(run_at, self.timezone)

    def next_after(self, after: _dt.datetime) -> _dt.datetime | None:
        if to_utc(after, self.timezone) < self.run_at:
            return self.run_at.astimezone(self.timezone)
        return None

    def previous_before(self, before: _dt.datetime) -> _dt.datetime | None:
        if self.run_at < to_utc(before, self.timezone):
            return self.run_at.astimezone(self.timezone)
        return None

    def describe(self) -> str:
        return f"once at {self.run_at.astimezone(self.timezone).isoformat()}"

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind, "at": self.run_at.isoformat(), "timezone": zone_name(self.timezone)}


# -- parsing ---------------------------------------------------------------------------

_UNIT_WORDS = {
    "s": "seconds", "sec": "seconds", "secs": "seconds", "second": "seconds", "seconds": "seconds",
    "m": "minutes", "min": "minutes", "mins": "minutes", "minute": "minutes", "minutes": "minutes",
    "h": "hours", "hr": "hours", "hrs": "hours", "hour": "hours", "hours": "hours",
    "d": "days", "day": "days", "days": "days",
    "w": "weeks", "week": "weeks", "weeks": "weeks",
}
_PERIOD_WORDS_RE = re.compile(r"^(?:(?P<count>\d+(?:\.\d+)?)\s*)?(?P<unit>[a-z]+)$")
_CLAUSE_WORDS = {"starting", "from", "at", "between", "until", "to"}


def _coerce_period(value: _dt.timedelta | str | float) -> _dt.timedelta:
    if isinstance(value, _dt.timedelta):
        period = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        period = _dt.timedelta(seconds=value)
    elif isinstance(value, str):
        period = parse_period(value)
    else:
        raise SchedulerError(f"invalid interval {value!r}; expected a duration such as '15m'")
    if period <= _dt.timedelta(0):
        raise SchedulerError(f"interval must be positive, got {format_duration(period)}")
    if period.microseconds:
        raise SchedulerError(f"interval must be a whole number of seconds, got {period.total_seconds()}s")
    return period


def parse_period(text: str) -> _dt.timedelta:
    """Parse ``15m``, ``1h30m``, ``PT2H``, ``2 hours``, ``hour`` or ``day``."""
    cleaned = text.strip().lower()
    words = _PERIOD_WORDS_RE.match(cleaned.replace(" ", ""))
    if words and words.group("unit") in _UNIT_WORDS:
        count = float(words.group("count") or 1)
        return _dt.timedelta(**{_UNIT_WORDS[words.group("unit")]: count})
    try:
        return parse_duration(cleaned)
    except TypeCoercionError:
        raise SchedulerError(
            f"invalid interval {text!r}; expected forms like '15m', '2 hours' or '1h30m'",
            details={"value": text},
        ) from None


def _split_clauses(words: list[str]) -> tuple[list[str], dict[str, str]]:
    head: list[str] = []
    clauses: dict[str, str] = {}
    current: str | None = None
    buffer: list[str] = []
    for word in words:
        lowered = word.lower()
        if lowered in _CLAUSE_WORDS or (lowered == "and" and current == "between"):
            if current is not None:
                if current in clauses:
                    raise SchedulerError(f"repeated '{current}' clause in schedule")
                clauses[current] = " ".join(buffer)
            current, buffer = ("between_end" if lowered == "and" else lowered), []
            continue
        (buffer if current is not None else head).append(word)
    if current is not None:
        clauses[current] = " ".join(buffer)
    for key, value in clauses.items():
        if not value:
            raise SchedulerError(f"'{key.replace('_end', '')}' clause in schedule is missing a value")
    return head, clauses


def _time_or_moment(text: str, tz: _dt.tzinfo) -> _dt.time | _dt.datetime:
    try:
        return parse_time_of_day(text)
    except SchedulerError:
        return parse_moment(text, tz)


def parse_interval(text: str, *, timezone: str | _dt.tzinfo | None = None) -> IntervalSchedule:
    """Parse ``every <period> [starting|at|from X] [between A and B | until B]``."""
    tz = get_timezone(timezone)
    words = text.split()
    if not words or words[0].lower() not in ("every", "@every"):
        raise SchedulerError(f"interval schedule must start with 'every': {text!r}")
    head, clauses = _split_clauses(words[1:])
    if not head:
        raise SchedulerError(f"interval schedule {text!r} is missing a period, e.g. 'every 15m'")
    options: dict[str, Any] = {"timezone": tz}
    start_words = [clauses.get(key) for key in ("starting", "from", "at") if clauses.get(key)]
    if len(start_words) > 1:
        raise SchedulerError(f"use only one of 'starting', 'from' or 'at' in {text!r}")
    if start_words:
        value = _time_or_moment(start_words[0], tz)
        options["start_time" if isinstance(value, _dt.time) else "start"] = value
    if "between" in clauses:
        if "between_end" not in clauses:
            raise SchedulerError(f"'between' needs 'and' in {text!r}, e.g. 'between 09:00 and 17:00'")
        if start_words:
            raise SchedulerError(f"'between' cannot be combined with a start clause in {text!r}")
        options["start_time"] = parse_time_of_day(clauses["between"])
        options["end_time"] = parse_time_of_day(clauses["between_end"])
    for key in ("until", "to"):
        if key in clauses:
            value = _time_or_moment(clauses[key], tz)
            options["end_time" if isinstance(value, _dt.time) else "end"] = value
    return IntervalSchedule(" ".join(head), **options)


def parse_schedule(
    text: str,
    *,
    timezone: str | _dt.tzinfo | None = None,
    now: _dt.datetime | None = None,
) -> Schedule:
    """Build a schedule from free text, choosing the type automatically.

    * ``every ...`` / ``@every ...`` -> :class:`IntervalSchedule`
    * ``once at <datetime>``, ``at <datetime>``, a bare ISO datetime or
      ``in <duration>`` (relative to ``now``) -> :class:`OneOffSchedule`
    * anything else (5/6 fields or an ``@`` macro) -> :class:`CronSchedule`
    """
    if not isinstance(text, str) or not text.strip():
        raise SchedulerError("schedule text must be a non-empty string", details={"value": text})
    stripped = text.strip()
    lowered = stripped.lower()
    first = lowered.split()[0]
    if first in ("every", "@every"):
        return parse_interval(stripped, timezone=timezone)
    if first == "in":
        reference = now if now is not None else utcnow()
        delay = parse_period(stripped[2:].strip())
        return OneOffSchedule(to_utc(reference) + delay, timezone=timezone)
    if first in ("once", "at"):
        rest = stripped.split(None, 1)[1] if " " in stripped else ""
        if rest.lower().startswith("at "):
            rest = rest[3:]
        if not rest:
            raise SchedulerError(f"one-off schedule {text!r} needs a date and time")
        return OneOffSchedule(rest.strip(), timezone=timezone)
    if re.match(r"^\d{4}-\d{2}-\d{2}", stripped):
        return OneOffSchedule(stripped, timezone=timezone)
    if stripped.startswith("@") or len(stripped.split()) in (5, 6):
        return CronSchedule(stripped, timezone=timezone)
    raise SchedulerError(
        f"cannot interpret schedule {text!r}; use a cron expression ('0 9 * * mon-fri'), "
        "an interval ('every 15m') or a one-off time ('once at 2025-01-01 09:00')",
        details={"value": text},
    )


def schedule_from_dict(data: Mapping[str, Any]) -> Schedule:
    """Inverse of :meth:`Schedule.to_dict`."""
    kind = data.get("type")
    timezone = data.get("timezone")
    if kind == "cron":
        expression = CronExpression(
            data["expression"], timezone=timezone, in_gap=data.get("in_gap"), in_overlap=data.get("in_overlap")
        )
        return CronSchedule(expression)
    if kind == "interval":
        return IntervalSchedule(
            _dt.timedelta(seconds=float(data["every"])),
            start_time=data.get("start_time"),
            end_time=data.get("end_time"),
            anchor=data.get("anchor"),
            start=data.get("start"),
            end=data.get("end"),
            timezone=timezone,
        )
    if kind == "once":
        return OneOffSchedule(data["at"], timezone=timezone)
    if kind == "text":
        return parse_schedule(data["value"], timezone=timezone)
    if str(kind) not in _SCHEDULE_FACTORIES and str(kind) in _BUNDLED_TYPES:
        importlib.import_module(_BUNDLED_TYPES[str(kind)], __package__)
    factory = _SCHEDULE_FACTORIES.get(str(kind))
    if factory is not None:
        return factory(data)
    known = ", ".join(sorted({"cron", "interval", "once", "text", *_BUNDLED_TYPES, *_SCHEDULE_FACTORIES}))
    raise SchedulerError(f"unknown schedule type {kind!r}; expected one of {known}", details={"data": dict(data)})


ScheduleFactory = Callable[[Mapping[str, Any]], Schedule]
_SCHEDULE_FACTORIES: dict[str, ScheduleFactory] = {}
#: Schedule types shipped in sibling modules that register themselves on import.
_BUNDLED_TYPES: dict[str, str] = {"calendar": ".calendars"}


def register_schedule_type(kind: str, factory: ScheduleFactory) -> None:
    """Teach :func:`schedule_from_dict` to rebuild an additional schedule type."""
    if kind in ("cron", "interval", "once", "text"):
        raise SchedulerError(f"schedule type {kind!r} is built in and cannot be replaced")
    _SCHEDULE_FACTORIES[kind] = factory


def coerce_schedule(value: Any, *, timezone: str | _dt.tzinfo | None = None) -> Schedule:
    """Accept a :class:`Schedule`, cron expression, text or dict."""
    if isinstance(value, Schedule):
        return value
    if isinstance(value, CronExpression):
        return CronSchedule(value)
    if isinstance(value, str):
        return parse_schedule(value, timezone=timezone)
    if isinstance(value, Mapping):
        data = dict(value)
        if timezone is not None:
            data.setdefault("timezone", zone_name(get_timezone(timezone)))
        return schedule_from_dict(data)
    raise SchedulerError(f"cannot build a schedule from {type(value).__name__}", details={"value": repr(value)})
