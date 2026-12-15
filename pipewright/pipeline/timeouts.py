"""Per-step timeouts and run deadlines.

Python threads cannot be interrupted, so :func:`run_with_timeout` runs the
work in a daemon thread and stops *waiting* for it once the timeout expires,
raising :class:`StepTimeout`.  The abandoned thread keeps running in the
background until the component returns; components that check
``ctx.cancel_token`` can stop early when the runner cancels them.
"""

from __future__ import annotations

import contextvars
import datetime as _dt
import threading
import time
from typing import Any, Callable, TypeVar

from ..core.errors import ConfigError, StepFailed
from ..core.types import format_duration
from .retry import parse_seconds

T = TypeVar("T")


class StepTimeout(StepFailed):
    """A step attempt did not finish within its timeout."""

    code = "step_timeout"

    def __init__(self, step: str, timeout: float, attempts: int = 1) -> None:
        super().__init__(step, TimeoutError(f"timed out after {_fmt(timeout)}"), attempts)
        self.message = f"step {step!r} timed out after {_fmt(timeout)}"
        self.timeout = timeout
        self.details["timeout"] = timeout


def _fmt(seconds: float) -> str:
    return format_duration(_dt.timedelta(seconds=seconds))


def parse_timeout(value: Any, *, step: str | None = None) -> float | None:
    """Normalise a timeout setting to seconds; ``None``, ``0`` and ``false`` disable it."""
    if value is None or value is False:
        return None
    where = f"timeout of step {step!r}" if step else "timeout"
    try:
        seconds = parse_seconds(value, what=where)
    except ConfigError as exc:
        if step:
            exc.details.setdefault("step", step)
        raise
    return seconds or None


def run_with_timeout(fn: Callable[[], T], timeout: float | None, *, step: str) -> T:
    """Run ``fn`` and return its result, raising :class:`StepTimeout` if it is too slow.

    Without a timeout ``fn`` runs in the calling thread.  Otherwise it runs
    in a daemon thread that inherits the caller's context variables;
    exceptions raised by ``fn`` are re-raised in the caller.
    """
    if timeout is None:
        return fn()
    outcome: dict[str, Any] = {}
    context = contextvars.copy_context()

    def target() -> None:
        try:
            outcome["value"] = context.run(fn)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            outcome["error"] = exc

    worker = threading.Thread(target=target, name=f"pipewright-step-{step}", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise StepTimeout(step, timeout)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


class Deadline:
    """An absolute point in time after which a run must stop starting work."""

    def __init__(self, seconds: float | None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.seconds = seconds
        self._clock = clock
        self._expires = None if seconds is None else clock() + seconds

    @property
    def remaining(self) -> float | None:
        """Seconds left, ``None`` for an unlimited deadline, never negative."""
        if self._expires is None:
            return None
        return max(self._expires - self._clock(), 0.0)

    @property
    def expired(self) -> bool:
        remaining = self.remaining
        return remaining is not None and remaining <= 0

    def cap(self, timeout: float | None) -> float | None:
        """The smaller of ``timeout`` and the time remaining."""
        remaining = self.remaining
        if remaining is None:
            return timeout
        if timeout is None:
            return remaining
        return min(timeout, remaining)

    def __repr__(self) -> str:
        return f"Deadline(seconds={self.seconds!r}, remaining={self.remaining!r})"
