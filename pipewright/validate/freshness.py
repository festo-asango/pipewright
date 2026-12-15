"""Freshness checks with an injectable clock.

A freshness rule passes when the newest timestamp in a column is no older
than ``max_age`` relative to "now".  "Now" comes from a :class:`Clock` so
tests and backfills can pin it::

    rule = FreshnessRule("updated_at", max_age="6h", clock=FixedClock(datetime(2024, 5, 1, tzinfo=UTC)))
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Protocol, Sequence

from ..core.errors import ConfigError, TypeCoercionError
from ..core.table import Table
from ..core.types import format_duration
from .rule import CheckResult, Rule, register_rule
from .values import UTC, parse_duration_option, resolve_columns, to_datetime


class Clock(Protocol):
    """Anything with a ``now()`` returning an aware :class:`datetime.datetime`."""

    def now(self) -> _dt.datetime: ...


class SystemClock:
    """The real wall clock, in UTC."""

    def now(self) -> _dt.datetime:
        return _dt.datetime.now(tz=UTC)

    def __repr__(self) -> str:
        return "SystemClock()"


class FixedClock:
    """A clock frozen at a given instant; :meth:`advance` moves it forward."""

    def __init__(self, instant: _dt.datetime | str) -> None:
        moment = to_datetime(instant)
        if moment is None:
            raise ConfigError("FixedClock requires a timestamp")
        self.instant = moment

    def now(self) -> _dt.datetime:
        return self.instant

    def advance(self, delta: _dt.timedelta | str | float) -> None:
        self.instant = self.instant + parse_duration_option(delta, "delta")

    def __repr__(self) -> str:
        return f"FixedClock({self.instant.isoformat()})"


def resolve_clock(clock: Clock | _dt.datetime | str | None) -> Clock:
    """Accept a clock, a fixed instant (datetime or ISO string) or ``None`` for the system clock."""
    if clock is None:
        return SystemClock()
    if isinstance(clock, (_dt.datetime, str)):
        return FixedClock(clock)
    if not callable(getattr(clock, "now", None)):
        raise ConfigError(f"clock must provide a now() method, got {type(clock).__name__}")
    return clock


def _timezone(name: str | None) -> _dt.tzinfo:
    if name is None or name.upper() == "UTC":
        return UTC
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    except ImportError:  # pragma: no cover - zoneinfo is part of 3.9+
        raise ConfigError("named time zones are not available on this platform") from None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"unknown time zone {name!r}", details={"timezone": name}) from None


@register_rule("freshness", aliases=("recency", "max_age"))
class FreshnessRule(Rule):
    """The newest value of a timestamp column is recent enough.

    Values may be datetimes, dates, ISO strings or epoch seconds/millis;
    naive timestamps are interpreted in ``timezone`` (UTC by default).
    ``future_tolerance`` additionally flags timestamps further in the future
    than the tolerance, a common symptom of time zone bugs.  An empty column
    fails unless ``allow_empty`` is set.
    """

    name = "freshness"
    scope = "table"

    def __init__(
        self,
        column: str,
        *,
        max_age: Any,
        clock: Clock | _dt.datetime | str | None = None,
        timezone: str = "UTC",
        future_tolerance: Any = None,
        allow_empty: bool = False,
        **common: Any,
    ) -> None:
        self._columns = resolve_columns(column, None, rule=self.name)
        self._max_age = parse_duration_option(max_age, "max_age")
        if self._max_age.total_seconds() <= 0:
            raise ConfigError("freshness: 'max_age' must be positive", details={"max_age": str(max_age)})
        self._tolerance = None if future_tolerance is None else parse_duration_option(future_tolerance, "future_tolerance")
        self.max_age = max_age
        self.clock = clock
        self._clock = resolve_clock(clock)
        self.timezone = timezone
        self._tz = _timezone(timezone)
        self.future_tolerance = future_tolerance
        self.allow_empty = bool(allow_empty)
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def latest(self, table: Table, indices: Sequence[int]) -> tuple[_dt.datetime | None, int]:
        """Newest timestamp among the selected rows and the number of unparsable values."""
        name = self._columns[0]
        rows = table.rows
        newest: _dt.datetime | None = None
        invalid = 0
        for index in indices:
            try:
                moment = to_datetime(rows[index][name], default_tz=self._tz)
            except TypeCoercionError:
                invalid += 1
                continue
            if moment is not None and (newest is None or moment > newest):
                newest = moment
        return newest, invalid

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        now = self._clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=self._tz)
        newest, invalid = self.latest(table, indices)
        expected = f"newest {self._columns[0]} within {format_duration(self._max_age)} of now"
        details: dict[str, Any] = {"now": now.isoformat(), "invalid_values": invalid}
        if newest is None:
            passed = self.allow_empty
            message = f"no timestamps in {self._columns[0]}" + ("" if passed else "; cannot establish freshness")
            return self.make_result(passed, message, expected=expected, checked_count=len(indices), details=details)
        age = now - newest
        details["latest"] = newest.isoformat()
        details["age"] = format_duration(age)
        problems = []
        if age > self._max_age:
            problems.append(f"latest {self._columns[0]} {newest.isoformat()} is {format_duration(age)} old, "
                            f"older than {format_duration(self._max_age)}")
        if self._tolerance is not None and -age > self._tolerance:
            problems.append(f"latest {self._columns[0]} {newest.isoformat()} is {format_duration(-age)} in the future")
        passed = not problems
        message = "; ".join(problems) if problems else f"latest {self._columns[0]} is {format_duration(age)} old"
        return self.make_result(
            passed, message, observed=age.total_seconds(), expected=expected,
            checked_count=len(indices), failing_count=0 if passed else 1, details=details,
        )
