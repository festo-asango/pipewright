"""Statistics over past runs kept in a checkpoint directory.

Every run executed with ``run_dir`` stores its step outcomes in the run
manifest (see :mod:`.checkpoints`).  :class:`RunHistory` aggregates them per
pipeline and per step: success rates, duration percentiles, retry counts and
flaky steps (steps that both failed and succeeded recently).  The median
step durations feed the critical-path scheduling of
:class:`~.threaded.ThreadedExecutor`.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any, Iterable

from .checkpoints import RunStore
from .results import StepResult, StepStatus


def percentile(values: list[float], fraction: float) -> float:
    """Linear-interpolated percentile of ``values`` (``fraction`` in ``[0, 1]``)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low, high = math.floor(position), math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


@dataclasses.dataclass
class StepStats:
    """Aggregated outcomes of one step across runs."""

    step: str
    runs: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    cached: int = 0
    retried: int = 0
    durations: list[float] = dataclasses.field(default_factory=list)
    last_status: str | None = None
    last_error: str | None = None
    statuses: list[str] = dataclasses.field(default_factory=list)

    def add(self, result: StepResult) -> None:
        self.runs += 1
        self.statuses.append(result.status.value)
        self.last_status = result.status.value
        if result.status is StepStatus.SUCCEEDED:
            self.succeeded += 1
            if result.cached:
                self.cached += 1
            elif not result.restored:
                self.durations.append(result.duration)
        elif result.status is StepStatus.FAILED:
            self.failed += 1
            self.last_error = result.error
        elif result.status is StepStatus.SKIPPED:
            self.skipped += 1
        if result.attempts > 1:
            self.retried += 1

    @property
    def executed(self) -> int:
        return self.succeeded + self.failed

    @property
    def failure_rate(self) -> float:
        return self.failed / self.executed if self.executed else 0.0

    @property
    def median_duration(self) -> float:
        return percentile(self.durations, 0.5)

    @property
    def p95_duration(self) -> float:
        return percentile(self.durations, 0.95)

    @property
    def flaky(self) -> bool:
        """Failed and succeeded within the window, or needed retries to pass."""
        return (self.failed > 0 and self.succeeded > 0) or self.retried > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "runs": self.runs,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "skipped": self.skipped,
            "cached": self.cached,
            "retried": self.retried,
            "failure_rate": round(self.failure_rate, 4),
            "median_duration": round(self.median_duration, 6),
            "p95_duration": round(self.p95_duration, 6),
            "max_duration": round(max(self.durations, default=0.0), 6),
            "last_status": self.last_status,
            "last_error": self.last_error,
            "flaky": self.flaky,
        }
