"""Retrying flaky operations with configurable backoff.

Three ways to use it::

    @retry(max_attempts=5, retry_on=ConnectionError, backoff=ExponentialBackoff(0.2))
    def fetch(): ...

    result = Retrying(max_attempts=3).call(fetch, url)

    for attempt in Retrying(deadline=30):
        with attempt:
            upload(chunk)

Sleeping and time measurement go through injectable ``sleep`` and ``clock``
callables, so tests can run retries instantly and deterministically.
"""

from __future__ import annotations

import dataclasses
import functools
import random
import time
from typing import Any, Callable, Iterator, TypeVar

from ..core.errors import ConfigError
from .errors import RetryError

__all__ = ["Attempt", "Backoff", "DecorrelatedJitterBackoff", "ExponentialBackoff", "FixedBackoff", "RetryState", "Retrying", "retry"]

F = TypeVar("F", bound=Callable[..., Any])


class Backoff:
    """Strategy computing the delay before the next attempt.

    ``attempt`` is the number of the attempt that just failed (starting at
    1) and ``previous`` the delay used before it (0 for the first failure).
    """

    def delay(self, attempt: int, previous: float) -> float:
        raise NotImplementedError

    def __call__(self, attempt: int, previous: float) -> float:
        return max(0.0, self.delay(attempt, previous))


@dataclasses.dataclass
class FixedBackoff(Backoff):
    """Wait the same ``seconds`` between attempts."""

    seconds: float = 1.0

    def delay(self, attempt: int, previous: float) -> float:
        return self.seconds


@dataclasses.dataclass
class ExponentialBackoff(Backoff):
    """``initial * multiplier ** (attempt - 1)`` capped at ``maximum``.

    ``jitter`` adds a random fraction of the delay (0.1 = up to +/-10%) so
    that many clients retrying at once spread out.
    """

    initial: float = 0.1
    multiplier: float = 2.0
    maximum: float = 30.0
    jitter: float = 0.0
    rng: random.Random = dataclasses.field(default_factory=random.Random, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.initial < 0 or self.multiplier < 1 or self.maximum < 0 or not 0 <= self.jitter <= 1:
            details = {"initial": self.initial, "multiplier": self.multiplier, "maximum": self.maximum, "jitter": self.jitter}
            raise ConfigError("invalid exponential backoff parameters", details=details)

    def delay(self, attempt: int, previous: float) -> float:
        base = min(self.maximum, self.initial * self.multiplier ** max(attempt - 1, 0))
        if self.jitter:
            base *= 1 + self.rng.uniform(-self.jitter, self.jitter)
        return min(base, self.maximum)
