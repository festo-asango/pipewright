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


@dataclasses.dataclass
class PipelineStats:
    """Aggregated outcomes of the recent runs of one pipeline."""

    pipeline: str
    runs: int = 0
    statuses: dict[str, int] = dataclasses.field(default_factory=dict)
    durations: list[float] = dataclasses.field(default_factory=list)
    steps: dict[str, StepStats] = dataclasses.field(default_factory=dict)
    last_run_id: str | None = None
    last_status: str | None = None

    @property
    def success_rate(self) -> float:
        return self.statuses.get("succeeded", 0) / self.runs if self.runs else 0.0

    @property
    def flaky_steps(self) -> list[str]:
        return [name for name, stats in self.steps.items() if stats.flaky]

    def slowest(self, count: int = 5) -> list[StepStats]:
        """Steps with the highest median duration."""
        return sorted(self.steps.values(), key=lambda s: s.median_duration, reverse=True)[:count]

    def to_dict(self) -> dict[str, Any]:
        return {
            "pipeline": self.pipeline,
            "runs": self.runs,
            "statuses": dict(self.statuses),
            "success_rate": round(self.success_rate, 4),
            "median_duration": round(percentile(self.durations, 0.5), 6),
            "last_run_id": self.last_run_id,
            "last_status": self.last_status,
            "flaky_steps": self.flaky_steps,
            "steps": [s.to_dict() for s in self.steps.values()],
        }

    def format(self) -> str:
        """Text table for terminals."""
        head = (
            f"pipeline {self.pipeline!r}: {self.runs} run(s), {self.success_rate:.0%} succeeded"
            + (f", last {self.last_status} ({self.last_run_id})" if self.last_run_id else "")
        )
        rows = [("step", "runs", "ok", "failed", "median", "p95", "flaky")]
        for stats in self.steps.values():
            rows.append(
                (
                    stats.step,
                    str(stats.runs),
                    str(stats.succeeded),
                    str(stats.failed),
                    f"{stats.median_duration:.3f}s",
                    f"{stats.p95_duration:.3f}s",
                    "yes" if stats.flaky else "",
                )
            )
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        lines = [head]
        lines.extend("  " + "  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in rows)
        return "\n".join(lines)


class RunHistory:
    """Reads run manifests from a :class:`RunStore` and aggregates them."""

    def __init__(self, store: RunStore | str) -> None:
        self.store = store if isinstance(store, RunStore) else RunStore(store)

    def attempts(self, pipeline: str, *, last: int | None = 20) -> list[tuple[str, str, list[StepResult]]]:
        """``(run_id, status, step results)`` per finished attempt, newest run first."""
        records: list[tuple[str, str, list[StepResult]]] = []
        manifests = self.store.list_runs(pipeline)
        for manifest in manifests[:last] if last is not None else manifests:
            for attempt in reversed(manifest.get("history", [])):
                results = [StepResult.from_dict(data) for data in attempt.get("steps", [])]
                records.append((manifest["run_id"], attempt.get("status", "unknown"), results))
        return records

    def stats(self, pipeline: str, *, last: int | None = 20) -> PipelineStats:
        """Aggregate the ``last`` runs of ``pipeline`` (all attempts of each run count)."""
        stats = PipelineStats(pipeline)
        for index, (run_id, status, results) in enumerate(self.attempts(pipeline, last=last)):
            if index == 0:
                stats.last_run_id, stats.last_status = run_id, status
            stats.runs += 1
            stats.statuses[status] = stats.statuses.get(status, 0) + 1
            total = 0.0
            for result in results:
                stats.steps.setdefault(result.step_id, StepStats(result.step_id)).add(result)
                total += result.duration
            stats.durations.append(total)
        return stats

    def expected_durations(self, pipeline: str, *, last: int | None = 20) -> dict[str, float]:
        """Median observed duration per step, for scheduling."""
        return {name: s.median_duration for name, s in self.stats(pipeline, last=last).steps.items() if s.durations}

    def pipelines(self) -> list[str]:
        """Names of all pipelines with stored runs."""
        return sorted({m.get("pipeline", "") for m in self.store.list_runs()} - {""})

    def summary(self, pipelines: Iterable[str] | None = None, *, last: int | None = 20) -> str:
        names = list(pipelines) if pipelines is not None else self.pipelines()
        if not names:
            return "no recorded runs"
        return "\n\n".join(self.stats(name, last=last).format() for name in names)
