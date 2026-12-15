"""Retry policies for pipeline steps.

A :class:`RetryPolicy` decides whether a failed attempt is retried and how
long to wait first.  Three backoff strategies are available:

``fixed``
    wait ``delay`` seconds between attempts;
``linear``
    wait ``delay * attempt`` seconds;
``exponential``
    wait ``delay * multiplier ** (attempt - 1)`` seconds.

Every strategy honours ``max_delay`` and ``jitter`` (a fraction by which the
delay is randomly spread to avoid synchronised retries).  ``retry_on`` and
``give_up_on`` restrict retries to exceptions whose class (or any base
class) has one of the given names.
"""

from __future__ import annotations

import dataclasses
import random
import re
import time
from typing import Any, Callable, Iterable, Mapping, TypeVar

from ..core.context import CancelToken
from ..core.errors import Cancelled, ConfigError, PipelineError, TypeCoercionError, suggest
from ..core.types import parse_duration

T = TypeVar("T")

BACKOFF_STRATEGIES = ("fixed", "linear", "exponential")
_POLICY_KEYS = (
    "max_attempts",
    "attempts",
    "retries",
    "backoff",
    "delay",
    "max_delay",
    "multiplier",
    "jitter",
    "retry_on",
    "give_up_on",
)
_MILLIS_RE = re.compile(r"^\d+(\.\d+)?ms$")
#: Exceptions that are never retried, whatever the policy says.
NEVER_RETRY = ("Cancelled", "KeyboardInterrupt", "SystemExit")


def parse_seconds(value: Any, *, what: str) -> float:
    """Accept seconds as a number or a duration string such as ``1m30s`` or ``250ms``."""
    if isinstance(value, bool):
        raise ConfigError(f"{what} must be a number of seconds, not a boolean", details={"setting": what})
    if isinstance(value, (int, float)):
        seconds = float(value)
    elif isinstance(value, str) and _MILLIS_RE.match(value.strip()):
        seconds = float(value.strip()[:-2]) / 1000.0
    elif isinstance(value, str):
        try:
            seconds = parse_duration(value).total_seconds()
        except TypeCoercionError:
            raise ConfigError(f"{what} {value!r} is not a valid duration", details={"setting": what}) from None
    elif hasattr(value, "total_seconds"):
        seconds = float(value.total_seconds())
    else:
        raise ConfigError(f"{what} must be a number of seconds or a duration string", details={"setting": what})
    if seconds < 0:
        raise ConfigError(f"{what} must not be negative", details={"setting": what, "value": seconds})
    return seconds
