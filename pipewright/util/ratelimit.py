"""Thread-safe rate limiters with injectable clocks.

:class:`TokenBucket` allows bursts up to ``capacity`` and refills at ``rate``
tokens per second; :class:`SlidingWindowLimiter` allows at most ``limit``
events in any ``window`` seconds.  :func:`rate_limited` wraps a function.
"""

from __future__ import annotations

import abc
import collections
import functools
import threading
import time
from typing import Any, Callable

from ..core.errors import ConfigError
from .errors import RateLimitExceeded

__all__ = ["Limiter", "SlidingWindowLimiter", "TokenBucket", "rate_limited"]


class Limiter(abc.ABC):
    """Common interface: non-blocking :meth:`try_acquire`, blocking :meth:`acquire` and :meth:`wait_time`."""

    _clock: Callable[[], float]
    _sleep: Callable[[float], None]

    @abc.abstractmethod
    def try_acquire(self, tokens: float = 1) -> bool:
        """Take ``tokens`` if that is allowed right now."""

    @abc.abstractmethod
    def wait_time(self, tokens: float = 1) -> float:
        """Seconds until ``tokens`` could be acquired (0 if they can be now)."""

    def acquire(self, tokens: float = 1, timeout: float | None = None) -> bool:
        """Block until ``tokens`` are available; ``False`` if ``timeout`` would be exceeded.

        Gives up immediately (without sleeping) when the required wait is
        already known to exceed the remaining timeout.
        """
        deadline = None if timeout is None else self._clock() + timeout
        while True:
            if self.try_acquire(tokens):
                return True
            wait = self.wait_time(tokens)
            if deadline is not None:
                remaining = deadline - self._clock()
                if wait > remaining:
                    return False
            self._sleep(max(wait, 1e-4))


class TokenBucket(Limiter):
    """Token bucket: ``rate`` tokens per second, holding at most ``capacity``.

    The bucket starts full.  Requests for more tokens than ``capacity`` can
    never succeed and raise :class:`~pipewright.core.errors.ConfigError`.
    """

    def __init__(self, rate: float, capacity: float | None = None, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if rate <= 0:
            raise ConfigError("token bucket rate must be positive", details={"rate": rate})
        self.rate = float(rate)
        self.capacity = float(capacity if capacity is not None else max(rate, 1))
        if self.capacity <= 0:
            raise ConfigError("token bucket capacity must be positive", details={"capacity": capacity})
        self._clock = clock
        self._sleep = sleep
        self._tokens = self.capacity
        self._updated = clock()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._updated)
        self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
        self._updated = now

    def _check(self, tokens: float) -> None:
        if tokens <= 0 or tokens > self.capacity:
            raise ConfigError(f"cannot acquire {tokens:g} token(s) from a bucket of capacity {self.capacity:g}", details={"tokens": tokens})

    @property
    def available(self) -> float:
        """Tokens currently in the bucket."""
        with self._lock:
            self._refill()
            return self._tokens

    def try_acquire(self, tokens: float = 1) -> bool:
        self._check(tokens)
        with self._lock:
            self._refill()
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False

    def wait_time(self, tokens: float = 1) -> float:
        self._check(tokens)
        with self._lock:
            self._refill()
            missing = tokens - self._tokens
            return max(0.0, missing / self.rate)


class SlidingWindowLimiter(Limiter):
    """At most ``limit`` acquisitions in any trailing ``window`` seconds."""

    def __init__(self, limit: int, window: float, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if limit < 1 or window <= 0:
            raise ConfigError("sliding window needs limit >= 1 and window > 0", details={"limit": limit, "window": window})
        self.limit = int(limit)
        self.window = float(window)
        self._clock = clock
        self._sleep = sleep
        self._events: collections.deque[float] = collections.deque()
        self._lock = threading.Lock()

    def _expire(self, now: float) -> None:
        cutoff = now - self.window
        while self._events and self._events[0] <= cutoff:
            self._events.popleft()

    def _check(self, tokens: float) -> int:
        count = int(tokens)
        if count != tokens or count < 1 or count > self.limit:
            raise ConfigError(f"cannot acquire {tokens!r} slot(s) from a window of limit {self.limit}", details={"tokens": tokens})
        return count

    @property
    def remaining(self) -> int:
        """Acquisitions still allowed in the current window."""
        with self._lock:
            self._expire(self._clock())
            return self.limit - len(self._events)

    def try_acquire(self, tokens: float = 1) -> bool:
        count = self._check(tokens)
        with self._lock:
            now = self._clock()
            self._expire(now)
            if len(self._events) + count > self.limit:
                return False
            self._events.extend([now] * count)
            return True

    def wait_time(self, tokens: float = 1) -> float:
        count = self._check(tokens)
        with self._lock:
            now = self._clock()
            self._expire(now)
            excess = len(self._events) + count - self.limit
            if excess <= 0:
                return 0.0
            return max(0.0, self._events[excess - 1] + self.window - now)


def rate_limited(limiter: Limiter, *, block: bool = True, timeout: float | None = None, tokens: float = 1) -> Callable:
    """Decorator that acquires from ``limiter`` before every call.

    With ``block=False`` (or when a blocking acquire times out) the call is
    refused with :class:`~pipewright.util.errors.RateLimitExceeded`, whose
    ``retry_after`` tells the caller how long to wait.
    """

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            allowed = limiter.acquire(tokens, timeout) if block else limiter.try_acquire(tokens)
            if not allowed:
                raise RateLimitExceeded(limiter.wait_time(tokens))
            return fn(*args, **kwargs)

        return wrapper

    return decorate
