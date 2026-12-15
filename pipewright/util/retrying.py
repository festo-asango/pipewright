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


@dataclasses.dataclass
class DecorrelatedJitterBackoff(Backoff):
    """"Decorrelated jitter": ``uniform(base, previous * 3)`` capped at ``cap``.

    Spreads retries well while still growing roughly exponentially; see the
    AWS Architecture Blog post "Exponential Backoff and Jitter".
    """

    base: float = 0.1
    cap: float = 30.0
    rng: random.Random = dataclasses.field(default_factory=random.Random, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.base <= 0 or self.cap < self.base:
            raise ConfigError("decorrelated jitter requires 0 < base <= cap", details={"base": self.base, "cap": self.cap})

    def delay(self, attempt: int, previous: float) -> float:
        upper = max(self.base, previous * 3)
        return min(self.cap, self.rng.uniform(self.base, upper))


@dataclasses.dataclass
class RetryState:
    """Snapshot handed to callbacks and predicates after each failed attempt."""

    attempt: int
    elapsed: float
    exception: BaseException | None = None
    result: Any = None
    next_delay: float = 0.0


def _exception_predicate(retry_on: Any) -> Callable[[BaseException], bool]:
    if isinstance(retry_on, type) and issubclass(retry_on, BaseException):
        return lambda exc: isinstance(exc, retry_on)
    if isinstance(retry_on, tuple) and all(isinstance(t, type) and issubclass(t, BaseException) for t in retry_on):
        return lambda exc: isinstance(exc, retry_on)
    if callable(retry_on):
        return retry_on
    raise ConfigError("retry_on must be an exception type, a tuple of exception types or a predicate", details={"retry_on": repr(retry_on)})


class Attempt:
    """Context manager for one attempt in ``for attempt in Retrying(): with attempt: ...``.

    Exceptions matching the retry policy are swallowed and recorded so the
    iterator can decide whether to try again; other exceptions propagate.
    """

    def __init__(self, retrying: "Retrying", number: int) -> None:
        self._retrying = retrying
        self.number = number
        self.exception: BaseException | None = None
        self.succeeded = False

    def __enter__(self) -> "Attempt":
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> bool:
        if exc is None:
            self.succeeded = True
            return False
        if self._retrying.should_retry_exception(exc):
            self.exception = exc
            return True
        return False


class Retrying:
    """A retry policy that can call functions, decorate them or drive a ``for`` loop.

    :param max_attempts: total attempts including the first (``None`` = unlimited,
        which requires a ``deadline``).
    :param deadline: give up once this many seconds have passed since the
        first attempt, or when the next sleep would pass it.
    :param backoff: a :class:`Backoff` or a number of seconds for a fixed delay.
    :param retry_on: exception type(s) or a predicate selecting retryable errors.
    :param retry_if_result: predicate on a return value that should be retried
        (e.g. ``lambda r: r is None``).
    :param on_retry: called with a :class:`RetryState` before each sleep.
    :param reraise: when giving up, re-raise the last exception itself instead
        of wrapping it in :class:`~pipewright.util.errors.RetryError`.
    """

    def __init__(self, *, max_attempts: int | None = 3, deadline: float | None = None, backoff: Backoff | float = 0.1,
                 retry_on: Any = Exception, retry_if_result: Callable[[Any], bool] | None = None,
                 on_retry: Callable[[RetryState], None] | None = None, reraise: bool = False,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        if max_attempts is None and deadline is None:
            raise ConfigError("unbounded retries need a deadline; set max_attempts or deadline")
        if max_attempts is not None and max_attempts < 1:
            raise ConfigError("max_attempts must be at least 1", details={"max_attempts": max_attempts})
        if deadline is not None and deadline <= 0:
            raise ConfigError("deadline must be positive", details={"deadline": deadline})
        self.max_attempts = max_attempts
        self.deadline = deadline
        self.backoff: Backoff = backoff if isinstance(backoff, Backoff) else FixedBackoff(float(backoff))
        self.should_retry_exception = _exception_predicate(retry_on)
        self.retry_if_result = retry_if_result
        self.on_retry = on_retry
        self.reraise = reraise
        self.sleep = sleep
        self.clock = clock
        self.statistics: dict[str, Any] = {}

    def _plan_next(self, state: RetryState, previous_delay: float) -> str | None:
        """Return a reason to stop, or ``None`` after computing ``state.next_delay``."""
        if self.max_attempts is not None and state.attempt >= self.max_attempts:
            return "attempts exhausted"
        state.next_delay = self.backoff(state.attempt, previous_delay)
        if self.deadline is not None and state.elapsed + state.next_delay > self.deadline:
            return f"deadline of {self.deadline:g}s exceeded"
        return None

    def _give_up(self, state: RetryState, reason: str) -> RetryError:
        self.statistics.update(attempts=state.attempt, elapsed=state.elapsed, gave_up=True)
        return RetryError(state.attempt, last_exception=state.exception, last_result=state.result, elapsed=state.elapsed, reason=reason)

    def _after_failure(self, state: RetryState, previous_delay: float) -> float:
        reason = self._plan_next(state, previous_delay)
        if reason is not None:
            error = self._give_up(state, reason)
            if self.reraise and state.exception is not None:
                raise state.exception
            if state.exception is not None:
                raise error from state.exception
            raise error
        if self.on_retry is not None:
            self.on_retry(state)
        if state.next_delay > 0:
            self.sleep(state.next_delay)
        return state.next_delay

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Call ``fn(*args, **kwargs)`` until it succeeds or the policy gives up."""
        start = self.clock()
        delay = 0.0
        attempt = 0
        self.statistics = {}
        while True:
            attempt += 1
            try:
                result = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - filtered by the policy below
                if not self.should_retry_exception(exc):
                    raise
                state = RetryState(attempt, self.clock() - start, exception=exc)
            else:
                if self.retry_if_result is None or not self.retry_if_result(result):
                    self.statistics.update(attempts=attempt, elapsed=self.clock() - start, gave_up=False)
                    return result
                state = RetryState(attempt, self.clock() - start, result=result)
            delay = self._after_failure(state, delay)

    def __call__(self, fn: F) -> F:
        """Use the policy as a decorator."""

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return self.call(fn, *args, **kwargs)

        wrapper.retrying = self  # type: ignore[attr-defined]
        return wrapper  # type: ignore[return-value]

    def __iter__(self) -> Iterator[Attempt]:
        """Yield :class:`Attempt` context managers until one succeeds.

        Results cannot be inspected in this form, so ``retry_if_result`` is
        not applied.
        """
        start = self.clock()
        delay = 0.0
        number = 0
        self.statistics = {}
        while True:
            number += 1
            attempt = Attempt(self, number)
            yield attempt
            if attempt.exception is None:
                if not attempt.succeeded:
                    raise ConfigError("each Attempt must be used as a context manager ('with attempt:')")
                self.statistics.update(attempts=number, elapsed=self.clock() - start, gave_up=False)
                return
            state = RetryState(number, self.clock() - start, exception=attempt.exception)
            delay = self._after_failure(state, delay)


def retry(fn: F | None = None, /, **options: Any) -> Any:
    """Decorator form of :class:`Retrying`; usable bare (``@retry``) or with its keyword arguments.

    The decorated function gains a ``retrying`` attribute exposing the
    policy (and its ``statistics`` after a call).
    """
    policy = Retrying(**options)
    return policy(fn) if fn is not None else policy
