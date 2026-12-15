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

    def output(self, step_id: str) -> Table:
        """Output table of ``step_id``; raises if the step produced none."""
        if step_id in self.outputs:
            return self.outputs[step_id]
        result = self.steps.get(step_id)
        state = f" (step {result.status.value})" if result else ""
        raise PipelineError(f"no output for step {step_id!r}{state}", details={"step": step_id})

    def timings(self) -> dict[str, float]:
        """Step durations, slowest first."""
        ordered = sorted(self.steps.values(), key=lambda r: r.duration, reverse=True)
        return {r.step_id: r.duration for r in ordered if r.status is not StepStatus.SKIPPED}

    def status_map(self) -> dict[str, str]:
        """``{step: status}`` with ``cached`` for cache hits (for diagrams)."""
        return {sid: ("cached" if r.cached else r.status.value) for sid, r in self.steps.items()}

    def raise_for_status(self) -> "RunResult":
        """Raise :class:`StepFailed` or :class:`Cancelled` unless the run succeeded."""
        if self.status is RunStatus.CANCELLED:
            raise Cancelled(self.error or f"run {self.run_id} was cancelled")
        if self.status is RunStatus.FAILED:
            failed = self.failed
            if failed:
                first = self.steps[failed[0]]
                error = StepFailed(first.step_id, RuntimeError(first.error or "failed"), max(first.attempts, 1))
                error.details["run_id"] = self.run_id
                raise error
            raise PipelineError(self.error or f"run {self.run_id} failed", details={"run_id": self.run_id})
        return self

    def to_dict(self, *, include_outputs: bool = False, max_rows: int | None = 100) -> dict[str, Any]:
        """JSON-friendly representation; outputs are included on request."""
        data: dict[str, Any] = {
            "run_id": self.run_id,
            "pipeline": self.pipeline,
            "status": self.status.value,
            "executor": self.executor,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration": round(self.duration, 6),
            "params": {k: to_jsonable(v) for k, v in self.params.items()},
            "steps": [r.to_dict() for r in self.steps.values()],
        }
        if self.error:
            data["error"] = self.error
        if include_outputs:
            data["outputs"] = {
                sid: {
                    "schema": table.schema.to_dict(),
                    "num_rows": table.num_rows,
                    "rows": [{k: to_jsonable(v) for k, v in row.items()} for row in (table.rows if max_rows is None else table.rows[:max_rows])],
                }
                for sid, table in self.outputs.items()
            }
        return data

    def summary(self) -> str:
        """Multi-line text report of the run."""
        counts = {s: len(self._with(s)) for s in StepStatus if self._with(s)}
        head = (
            f"run {self.run_id} of {self.pipeline!r}: {self.status.value.upper()} in {_fmt(self.duration)} "
            f"(started {_stamp(self.started_at)} UTC)"
        )
        tally = ", ".join(f"{n} {s.value}" for s, n in counts.items())
        lines = [head, f"steps: {len(self.steps)} ({tally})" if tally else "steps: 0"]
        rows = [("step", "status", "attempts", "rows in", "rows out", "time", "note")]
        for r in self.steps.values():
            note = r.error or r.reason or ""
            if r.cached:
                note = "cached" + (f"; {note}" if note else "")
            if r.restored:
                note = "restored" + (f"; {note}" if note else "")
            if r.warnings:
                note = (note + "; " if note else "") + f"{len(r.warnings)} warning(s)"
            rows.append(
                (
                    r.step_id,
                    r.status.value,
                    str(r.attempts),
                    "-" if r.rows_in is None else str(r.rows_in),
                    "-" if r.rows_out is None else str(r.rows_out),
                    _fmt(r.duration) if r.status is not StepStatus.SKIPPED else "-",
                    note if len(note) <= 60 else note[:57] + "...",
                )
            )
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
        for index, row in enumerate(rows):
            lines.append("  " + "  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())
            if index == 0:
                lines.append("  " + "  ".join("-" * w for w in widths))
        if self.error and not self.failed:
            lines.append(f"error: {self.error}")
        return "\n".join(lines)


def to_jsonable(value: Any) -> Any:
    """Convert parameter values and rows to JSON-compatible data."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    return str(value)


def overall_status(results: Iterable[StepResult], *, cancelled: bool = False) -> RunStatus:
    """Run status implied by step results."""
    if cancelled:
        return RunStatus.CANCELLED
    statuses = [r.status for r in results]
    if StepStatus.FAILED in statuses:
        return RunStatus.FAILED
    if StepStatus.CANCELLED in statuses:
        return RunStatus.CANCELLED
    return RunStatus.SUCCEEDED
