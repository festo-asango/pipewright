"""Outcomes of pipeline runs: per-step and per-run results."""

from __future__ import annotations

import dataclasses
import datetime as _dt
import enum
from typing import Any, Iterable, Mapping

from ..core.errors import Cancelled, PipelineError, StepFailed
from ..core.table import Table
from ..core.types import format_duration


class StepStatus(str, enum.Enum):
    """Lifecycle state of one step within a run."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"

    def __str__(self) -> str:
        return self.value

    @property
    def is_final(self) -> bool:
        return self not in (StepStatus.PENDING, StepStatus.RUNNING)

    @property
    def blocks_downstream(self) -> bool:
        """Whether dependents of a step in this state cannot run."""
        return self in (StepStatus.FAILED, StepStatus.SKIPPED, StepStatus.CANCELLED)


class RunStatus(str, enum.Enum):
    """Overall outcome of a run."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    def __str__(self) -> str:
        return self.value


@dataclasses.dataclass
class StepResult:
    """What happened to one step.

    ``rows_in`` counts rows across all input tables; ``rows_out`` is the
    output row count (rows written, for sinks).  ``cached`` marks outputs
    served from the step cache and ``restored`` outputs loaded from a
    checkpoint of an earlier attempt of the same run.
    """

    step_id: str
    status: StepStatus = StepStatus.PENDING
    kind: str = ""
    component: str = ""
    attempts: int = 0
    started_at: float | None = None
    finished_at: float | None = None
    duration: float = 0.0
    rows_in: int | None = None
    rows_out: int | None = None
    error: str | None = None
    error_type: str | None = None
    cached: bool = False
    restored: bool = False
    reason: str | None = None
    warnings: list[str] = dataclasses.field(default_factory=list)
    cache_key: str | None = None
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status is StepStatus.SUCCEEDED

    @property
    def failed(self) -> bool:
        return self.status is StepStatus.FAILED

    @property
    def skipped(self) -> bool:
        return self.status is StepStatus.SKIPPED

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "step": self.step_id,
            "status": self.status.value,
            "kind": self.kind,
            "component": self.component,
            "attempts": self.attempts,
            "duration": round(self.duration, 6),
        }
        optional = {
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "rows_in": self.rows_in,
            "rows_out": self.rows_out,
            "error": self.error,
            "error_type": self.error_type,
            "reason": self.reason,
            "cache_key": self.cache_key,
        }
        data.update({k: v for k, v in optional.items() if v is not None})
        if self.cached:
            data["cached"] = True
        if self.restored:
            data["restored"] = True
        if self.warnings:
            data["warnings"] = list(self.warnings)
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "StepResult":
        return cls(
            step_id=data["step"],
            status=StepStatus(data.get("status", "pending")),
            kind=data.get("kind", ""),
            component=data.get("component", ""),
            attempts=int(data.get("attempts", 0)),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            duration=float(data.get("duration", 0.0)),
            rows_in=data.get("rows_in"),
            rows_out=data.get("rows_out"),
            error=data.get("error"),
            error_type=data.get("error_type"),
            cached=bool(data.get("cached", False)),
            restored=bool(data.get("restored", False)),
            reason=data.get("reason"),
            warnings=list(data.get("warnings", [])),
            cache_key=data.get("cache_key"),
            metadata=dict(data.get("metadata", {})),
        )

    def describe(self) -> str:
        """One line such as ``paid: succeeded in 12ms (100 -> 42 rows)``."""
        text = f"{self.step_id}: {self.status.value}"
        if self.status is StepStatus.SUCCEEDED:
            text += f" in {_fmt(self.duration)}"
            if self.rows_out is not None:
                text += f" ({self.rows_in} -> {self.rows_out} rows)" if self.rows_in is not None else f" ({self.rows_out} rows)"
            if self.cached:
                text += " [cached]"
            if self.restored:
                text += " [restored]"
        if self.attempts > 1:
            text += f" after {self.attempts} attempts"
        if self.error:
            text += f": {self.error}"
        elif self.reason:
            text += f" ({self.reason})"
        return text


def _fmt(seconds: float) -> str:
    return format_duration(_dt.timedelta(seconds=seconds))


def _stamp(epoch: float | None) -> str:
    if epoch is None:
        return "-"
    return _dt.datetime.fromtimestamp(epoch, tz=_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@dataclasses.dataclass
class RunResult:
    """Everything a run produced: status, per-step results and output tables."""

    run_id: str
    pipeline: str
    status: RunStatus
    steps: dict[str, StepResult] = dataclasses.field(default_factory=dict)
    params: dict[str, Any] = dataclasses.field(default_factory=dict)
    outputs: dict[str, Table] = dataclasses.field(default_factory=dict)
    started_at: float | None = None
    finished_at: float | None = None
    executor: str = ""
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status is RunStatus.SUCCEEDED

    @property
    def duration(self) -> float:
        if self.started_at is None or self.finished_at is None:
            return 0.0
        return max(self.finished_at - self.started_at, 0.0)

    def _with(self, *statuses: StepStatus) -> list[str]:
        return [sid for sid, r in self.steps.items() if r.status in statuses]

    @property
    def succeeded(self) -> list[str]:
        return self._with(StepStatus.SUCCEEDED)

    @property
    def failed(self) -> list[str]:
        return self._with(StepStatus.FAILED)

    @property
    def skipped(self) -> list[str]:
        return self._with(StepStatus.SKIPPED)

    @property
    def cancelled(self) -> list[str]:
        return self._with(StepStatus.CANCELLED)

    @property
    def cached(self) -> list[str]:
        return [sid for sid, r in self.steps.items() if r.cached]

    def __getitem__(self, step_id: str) -> StepResult:
        try:
            return self.steps[step_id]
        except KeyError:
            raise PipelineError(f"run {self.run_id} has no result for step {step_id!r}", details={"step": step_id}) from None
