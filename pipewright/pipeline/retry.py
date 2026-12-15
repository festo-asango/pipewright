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


@dataclasses.dataclass(frozen=True)
class RetryPolicy:
    """How often and how patiently a step is retried."""

    max_attempts: int = 1
    backoff: str = "fixed"
    delay: float = 0.0
    max_delay: float | None = None
    multiplier: float = 2.0
    jitter: float = 0.0
    retry_on: tuple[str, ...] = ()
    give_up_on: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.max_attempts, bool) or not isinstance(self.max_attempts, int) or self.max_attempts < 1:
            raise ConfigError(
                f"max_attempts must be a positive integer, got {self.max_attempts!r}",
                details={"setting": "max_attempts"},
            )
        if self.backoff not in BACKOFF_STRATEGIES:
            hint = suggest(str(self.backoff), BACKOFF_STRATEGIES)
            message = f"unknown backoff strategy {self.backoff!r}; expected one of {', '.join(BACKOFF_STRATEGIES)}"
            if hint:
                message += f" (did you mean {hint!r}?)"
            raise ConfigError(message, details={"setting": "backoff"})
        object.__setattr__(self, "delay", parse_seconds(self.delay, what="delay"))
        if self.max_delay is not None:
            object.__setattr__(self, "max_delay", parse_seconds(self.max_delay, what="max_delay"))
        if not isinstance(self.multiplier, (int, float)) or self.multiplier < 1:
            raise ConfigError("multiplier must be a number >= 1", details={"setting": "multiplier"})
        if not isinstance(self.jitter, (int, float)) or not 0 <= self.jitter <= 1:
            raise ConfigError("jitter must be a fraction between 0 and 1", details={"setting": "jitter"})
        object.__setattr__(self, "retry_on", _names(self.retry_on, "retry_on"))
        object.__setattr__(self, "give_up_on", _names(self.give_up_on, "give_up_on"))

    @property
    def retries(self) -> int:
        """Number of retries after the first attempt."""
        return self.max_attempts - 1

    @property
    def enabled(self) -> bool:
        return self.max_attempts > 1

    def base_delay(self, attempt: int) -> float:
        """Delay after failed attempt number ``attempt`` (1-based), before jitter."""
        if self.backoff == "fixed":
            value = self.delay
        elif self.backoff == "linear":
            value = self.delay * attempt
        else:
            value = self.delay * self.multiplier ** (attempt - 1)
        if self.max_delay is not None:
            value = min(value, self.max_delay)
        return value

    def compute_delay(self, attempt: int, rng: random.Random | None = None) -> float:
        """Delay to wait after attempt ``attempt`` failed, including jitter."""
        value = self.base_delay(attempt)
        if self.jitter and value:
            spread = value * self.jitter
            value += (rng or random).uniform(-spread, spread)
            if self.max_delay is not None:
                value = min(value, self.max_delay)
        return max(value, 0.0)

    def schedule(self) -> list[float]:
        """Nominal (jitter-free) delays between all attempts."""
        return [self.base_delay(attempt) for attempt in range(1, self.max_attempts)]

    def matches(self, exc: BaseException) -> bool:
        """Whether the policy allows retrying after ``exc`` at all."""
        names = exception_names(exc)
        if names & set(NEVER_RETRY):
            return False
        if self.give_up_on and names & set(self.give_up_on):
            return False
        if not self.retry_on:
            return isinstance(exc, Exception)
        return bool(names & set(self.retry_on))

    def should_retry(self, exc: BaseException, attempt: int) -> bool:
        """True if attempt ``attempt`` failed with ``exc`` and another is allowed."""
        return attempt < self.max_attempts and self.matches(exc)

    @classmethod
    def from_config(cls, value: Any) -> "RetryPolicy | None":
        """Parse a retry setting from configuration.

        Accepts ``None``/``false`` (no policy), an integer (number of
        attempts), a strategy name (three attempts with one second base
        delay), or a table with the dataclass fields.  ``attempts`` is an
        alias of ``max_attempts``; ``retries`` counts retries after the first
        attempt.
        """
        if value is None or value is False:
            return None
        if isinstance(value, RetryPolicy):
            return value
        if value is True:
            return cls(max_attempts=3, backoff="exponential", delay=1.0)
        if isinstance(value, int):
            return cls(max_attempts=value)
        if isinstance(value, str):
            return cls(max_attempts=3, backoff=value.strip().lower(), delay=1.0)
        if not isinstance(value, Mapping):
            raise ConfigError(
                "retry must be a number of attempts, a backoff name or a table",
                details={"setting": "retry"},
            )
        unknown = [k for k in value if k not in _POLICY_KEYS]
        if unknown:
            hint = suggest(unknown[0], _POLICY_KEYS)
            message = f"unknown retry setting {unknown[0]!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise ConfigError(message, details={"setting": unknown[0]})
        kwargs: dict[str, Any] = {}
        if "retries" in value:
            kwargs["max_attempts"] = _int(value["retries"], "retries") + 1
        for key in ("attempts", "max_attempts"):
            if key in value:
                kwargs["max_attempts"] = _int(value[key], key)
        for key in ("backoff", "delay", "max_delay", "multiplier", "jitter", "retry_on", "give_up_on"):
            if key in value:
                kwargs[key] = value[key]
        if isinstance(kwargs.get("backoff"), str):
            kwargs["backoff"] = kwargs["backoff"].strip().lower()
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        """Settings that differ from the defaults (round-trips through :meth:`from_config`)."""
        defaults = RetryPolicy()
        data: dict[str, Any] = {"max_attempts": self.max_attempts}
        for f in dataclasses.fields(self):
            if f.name == "max_attempts":
                continue
            value = getattr(self, f.name)
            if value != getattr(defaults, f.name):
                data[f.name] = list(value) if isinstance(value, tuple) else value
        return data

    def describe(self) -> str:
        """Human readable summary, e.g. ``3 attempts, exponential backoff from 1s``."""
        if not self.enabled:
            return "no retries"
        text = f"{self.max_attempts} attempts"
        if self.delay:
            text += f", {self.backoff} backoff from {self.delay:g}s"
            if self.backoff == "exponential":
                text += f" (x{self.multiplier:g})"
            if self.max_delay is not None:
                text += f", max {self.max_delay:g}s"
            if self.jitter:
                text += f", jitter {self.jitter:.0%}"
        if self.retry_on:
            text += f", on {', '.join(self.retry_on)}"
        return text


def _int(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"retry setting {key!r} must be an integer", details={"setting": key})
    return value


def _names(value: Any, key: str) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if isinstance(value, type):
        value = [value]
    if not isinstance(value, Iterable):
        raise ConfigError(f"{key} must be a list of exception class names", details={"setting": key})
    names: list[str] = []
    for item in value:
        if isinstance(item, type):
            names.append(item.__name__)
        elif isinstance(item, str) and item.strip():
            names.append(item.strip())
        else:
            raise ConfigError(f"{key} entries must be exception class names, got {item!r}", details={"setting": key})
    return tuple(dict.fromkeys(names))


def exception_names(exc: BaseException) -> set[str]:
    """Short and qualified names of the exception's class and its bases."""
    names: set[str] = set()
    for cls in type(exc).__mro__:
        names.add(cls.__name__)
        names.add(f"{cls.__module__}.{cls.__qualname__}")
    return names


NO_RETRY = RetryPolicy()


class RetryExhausted(PipelineError):
    """Raised by :func:`call_with_retry` when the last allowed attempt failed."""

    code = "retry_exhausted"

    def __init__(self, last_error: BaseException, attempts: int, history: list["AttemptRecord"]) -> None:
        super().__init__(
            f"gave up after {attempts} attempt(s): {last_error}",
            details={"attempts": attempts, "error_type": type(last_error).__name__},
        )
        self.last_error = last_error
        self.attempts = attempts
        self.history = history


@dataclasses.dataclass(frozen=True)
class AttemptRecord:
    """One failed attempt: its number, the error and the delay that followed."""

    attempt: int
    error: BaseException
    delay: float
    duration: float


RetryCallback = Callable[[int, BaseException, float], None]


def call_with_retry(
    fn: Callable[[int], T],
    policy: RetryPolicy | None,
    *,
    on_retry: RetryCallback | None = None,
    cancel_token: CancelToken | None = None,
    rng: random.Random | None = None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[T, int]:
    """Call ``fn(attempt)`` until it succeeds or the policy gives up.

    Returns ``(result, attempts)``.  Before each retry ``on_retry(attempt,
    error, delay)`` is called.  Waiting honours ``cancel_token``: a
    cancellation during backoff raises :class:`Cancelled`.  When no further
    attempt is allowed, :class:`RetryExhausted` wraps the last error; errors
    the policy does not match propagate unchanged after one attempt.
    """
    policy = policy or NO_RETRY
    history: list[AttemptRecord] = []
    attempt = 0
    while True:
        attempt += 1
        if cancel_token is not None:
            cancel_token.raise_if_cancelled()
        started = time.perf_counter()
        try:
            return fn(attempt), attempt
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - policy decides what to retry
            elapsed = time.perf_counter() - started
            if not policy.should_retry(exc, attempt):
                if attempt == 1 and not policy.matches(exc):
                    raise
                history.append(AttemptRecord(attempt, exc, 0.0, elapsed))
                raise RetryExhausted(exc, attempt, history) from exc
            delay = policy.compute_delay(attempt, rng)
            history.append(AttemptRecord(attempt, exc, delay, elapsed))
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            _wait(delay, cancel_token, sleep)


def _wait(delay: float, cancel_token: CancelToken | None, sleep: Callable[[float], None] | None) -> None:
    if delay <= 0:
        return
    if sleep is not None:
        sleep(delay)
    elif cancel_token is not None:
        if cancel_token.wait(delay):
            raise Cancelled(cancel_token.reason or "cancelled during retry backoff")
    else:
        time.sleep(delay)
