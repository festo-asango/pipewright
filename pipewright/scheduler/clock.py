"""Clocks: the real one and a controllable one for tests and simulations.

The scheduler never calls :func:`time.time` or :func:`time.sleep` directly;
it asks its :class:`Clock`.  With :class:`FakeClock` a simulated week of
scheduling runs in milliseconds because sleeping simply advances the clock.
"""

from __future__ import annotations

import abc
import datetime as _dt
import threading
import time

from ..core.errors import SchedulerError
from .tzutil import UTC, parse_moment, to_utc


class Clock(abc.ABC):
    """Source of the current time and of waiting."""

    @abc.abstractmethod
    def now(self) -> _dt.datetime:
        """Current time as an aware UTC datetime."""

    @abc.abstractmethod
    def sleep(self, seconds: float, stop: threading.Event | None = None) -> bool:
        """Wait up to ``seconds``; return True if ``stop`` was set meanwhile."""

    @abc.abstractmethod
    def monotonic(self) -> float:
        """Seconds from an arbitrary origin, never going backwards."""


class SystemClock(Clock):
    """Wall-clock time; sleeping can be interrupted through ``stop``."""

    def now(self) -> _dt.datetime:
        return _dt.datetime.now(tz=UTC)

    def sleep(self, seconds: float, stop: threading.Event | None = None) -> bool:
        seconds = max(0.0, seconds)
        if stop is None:
            time.sleep(seconds)
            return False
        return stop.wait(seconds)

    def monotonic(self) -> float:
        return time.monotonic()


class FakeClock(Clock):
    """A manually driven clock.

    ``sleep`` advances time instantly and records the requested duration in
    :attr:`sleeps`, so tests can assert how the scheduler waited.
    """

    def __init__(self, start: _dt.datetime | str | None = None) -> None:
        if start is None:
            start = _dt.datetime(2024, 1, 1, tzinfo=UTC)
        self._origin = parse_moment(start) if isinstance(start, str) else to_utc(start)
        self._now = self._origin
        self._lock = threading.RLock()
        self.sleeps: list[float] = []

    def now(self) -> _dt.datetime:
        with self._lock:
            return self._now

    def monotonic(self) -> float:
        with self._lock:
            return (self._now - self._origin).total_seconds()

    def advance(self, amount: float | _dt.timedelta) -> _dt.datetime:
        """Move forward by ``amount`` (seconds or a timedelta)."""
        delta = amount if isinstance(amount, _dt.timedelta) else _dt.timedelta(seconds=amount)
        if delta < _dt.timedelta(0):
            raise SchedulerError("a fake clock cannot move backwards; use set(..., allow_backwards=True)")
        return self.set(self.now() + delta)

    def set(self, moment: _dt.datetime | str, *, allow_backwards: bool = False) -> _dt.datetime:
        """Jump to ``moment``."""
        target = parse_moment(moment) if isinstance(moment, str) else to_utc(moment)
        with self._lock:
            if target < self._now and not allow_backwards:
                raise SchedulerError(
                    f"cannot set fake clock back from {self._now.isoformat()} to {target.isoformat()}",
                )
            self._now = target
        return target

    def sleep(self, seconds: float, stop: threading.Event | None = None) -> bool:
        if stop is not None and stop.is_set():
            return True
        seconds = max(0.0, seconds)
        self.sleeps.append(seconds)
        self.advance(seconds)
        return stop.is_set() if stop is not None else False

    def __repr__(self) -> str:
        return f"FakeClock({self.now().isoformat()})"
