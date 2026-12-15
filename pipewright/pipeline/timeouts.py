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
