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
