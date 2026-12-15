"""Lifecycle events published while a pipeline runs.

Runners publish on ``ctx.events``:

=================  ==========================================================
``run.started``    pipeline, params, step ids to run, executor
``step.started``   step, kind, component, attempt
``step.retry``     step, attempt that failed, error, delay before the retry
``step.finished``  step, status, duration, rows in/out, cached, restored,
                   inputs (upstream step ids) and outputs (the step's own id)
``step.failed``    step, error, error type, attempts
``step.skipped``   step, reason
``run.finished``   status, duration, per-status counts
=================  ==========================================================

Every payload carries ``run_id``.  :class:`ProgressPrinter`, :class:`EventLog`
and :class:`RunTimeline` are ready-made subscribers for terminals, audit files
and timing analysis.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Iterable, Mapping, TextIO

from ..core.context import RunContext
from ..core.events import Event, EventBus, Subscription
from .results import RunResult, StepResult, StepStatus, to_jsonable

RUN_STARTED = "run.started"
RUN_FINISHED = "run.finished"
STEP_STARTED = "step.started"
STEP_FINISHED = "step.finished"
STEP_FAILED = "step.failed"
STEP_SKIPPED = "step.skipped"
STEP_RETRY = "step.retry"

ALL_EVENTS = (RUN_STARTED, STEP_STARTED, STEP_RETRY, STEP_FINISHED, STEP_FAILED, STEP_SKIPPED, RUN_FINISHED)


class RunEvents:
    """Publishes the standard run events for one pipeline run."""

    def __init__(self, ctx: RunContext, pipeline: str, *, inputs: Mapping[str, Iterable[str]] | None = None) -> None:
        self.ctx = ctx
        self.pipeline = pipeline
        #: Upstream step ids per step, reported as lineage in ``step.finished``.
        self.inputs = {step: list(upstream) for step, upstream in (inputs or {}).items()}

    def _emit(self, event: str, **payload: Any) -> None:
        data = {"run_id": self.ctx.run_id, "pipeline": self.pipeline}
        data.update(payload)
        self.ctx.events.publish(event, data)

    def run_started(self, steps: Iterable[str], params: Mapping[str, Any], *, executor: str) -> None:
        self._emit(RUN_STARTED, steps=list(steps), params=to_jsonable(dict(params)), executor=executor)

    def step_started(self, step: str, *, kind: str, component: str, attempt: int = 1) -> None:
        self._emit(STEP_STARTED, step=step, kind=kind, component=component, attempt=attempt)

    def step_retry(self, step: str, attempt: int, error: BaseException, delay: float) -> None:
        self._emit(
            STEP_RETRY,
            step=step,
            attempt=attempt,
            error=str(error),
            error_type=type(error).__name__,
            delay=round(delay, 6),
        )

    def step_finished(self, result: StepResult) -> None:
        if result.status is StepStatus.FAILED:
            self._emit(
                STEP_FAILED,
                step=result.step_id,
                error=result.error,
                error_type=result.error_type,
                attempts=result.attempts,
                duration=round(result.duration, 6),
            )
        elif result.status in (StepStatus.SKIPPED, StepStatus.CANCELLED):
            self._emit(STEP_SKIPPED, step=result.step_id, reason=result.reason, status=result.status.value)
        else:
            self._emit(
                STEP_FINISHED,
                step=result.step_id,
                status=result.status.value,
                duration=round(result.duration, 6),
                attempts=result.attempts,
                rows_in=result.rows_in,
                rows_out=result.rows_out,
                cached=result.cached,
                restored=result.restored,
                warnings=list(result.warnings),
                inputs=self.inputs.get(result.step_id, []),
                outputs=[result.step_id],
            )

    def run_finished(self, result: RunResult) -> None:
        counts: dict[str, int] = {}
        for step in result.steps.values():
            counts[step.status.value] = counts.get(step.status.value, 0) + 1
        self._emit(
            RUN_FINISHED,
            status=result.status.value,
            duration=round(result.duration, 6),
            counts=counts,
            error=result.error,
        )


class ProgressPrinter:
    """Writes one human-readable line per event to a text stream."""

    def __init__(self, bus: EventBus, stream: TextIO, *, verbose: bool = False) -> None:
        self.stream = stream
        self.verbose = verbose
        self._lock = threading.Lock()
        self._subs: list[Subscription] = [bus.subscribe("run.*", self._handle), bus.subscribe("step.*", self._handle)]

    def format(self, event: Event) -> str | None:
        p = event.payload
        kind = event.kind
        if kind == RUN_STARTED:
            return f"run {p.get('run_id')}: starting {p.get('pipeline')} ({len(p.get('steps', []))} steps, {p.get('executor')})"
        if kind == STEP_STARTED:
            return f"  > {p.get('step')} ({p.get('kind')}: {p.get('component')})" if self.verbose else None
        if kind == STEP_RETRY:
            return f"  ! {p.get('step')} attempt {p.get('attempt')} failed ({p.get('error')}); retrying in {p.get('delay'):g}s"
        if kind == STEP_FINISHED:
            flags = " [cached]" if p.get("cached") else (" [restored]" if p.get("restored") else "")
            rows = f", {p.get('rows_out')} rows" if p.get("rows_out") is not None else ""
            return f"  ok {p.get('step')} in {p.get('duration'):.3f}s{rows}{flags}"
        if kind == STEP_FAILED:
            return f"  FAILED {p.get('step')}: {p.get('error')}"
        if kind == STEP_SKIPPED:
            return f"  - {p.get('step')} {p.get('status', 'skipped')}: {p.get('reason')}" if self.verbose else None
        if kind == RUN_FINISHED:
            counts = ", ".join(f"{n} {s}" for s, n in sorted(p.get("counts", {}).items()))
            return f"run {p.get('run_id')}: {str(p.get('status')).upper()} in {p.get('duration'):.3f}s ({counts})"
        return None

    def _handle(self, event: Event) -> None:
        line = self.format(event)
        if line is not None:
            with self._lock:
                self.stream.write(line + "\n")
                self.stream.flush()

    def close(self) -> None:
        for sub in self._subs:
            sub.cancel()
        self._subs.clear()


class EventLog:
    """Appends every matching event to a JSON Lines file."""

    def __init__(self, bus: EventBus, path: str | Path, pattern: str = "*") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._sub = bus.subscribe(pattern, self._handle)

    def _handle(self, event: Event) -> None:
        record = {"kind": event.kind, "timestamp": event.timestamp, **to_jsonable(event.payload)}
        line = json.dumps(record, sort_keys=True)
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def close(self) -> None:
        self._sub.cancel()

    @staticmethod
    def read(path: str | Path) -> list[dict[str, Any]]:
        """Load a log written by :class:`EventLog`."""
        target = Path(path)
        if not target.exists():
            return []
        with target.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]


class RunTimeline:
    """Records when each step started and finished, for a Gantt-style view.

    Useful with the threaded executor to see which steps overlapped and
    where the run spent its time.
    """

    def __init__(self, bus: EventBus) -> None:
        self.started: dict[str, float] = {}
        self.finished: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()
        self._subs = [bus.subscribe(STEP_STARTED, self._on_start), bus.subscribe("step.*", self._on_end)]

    def _on_start(self, event: Event) -> None:
        with self._lock:
            self.started.setdefault(event.payload["step"], event.timestamp)

    def _on_end(self, event: Event) -> None:
        if event.kind not in (STEP_FINISHED, STEP_FAILED):
            return
        status = "failed" if event.kind == STEP_FAILED else str(event.payload.get("status", "succeeded"))
        with self._lock:
            self.finished[event.payload["step"]] = (event.timestamp, status)

    def spans(self) -> list[tuple[str, float, float, str]]:
        """``(step, start, end, status)`` relative to the first start, in start order."""
        with self._lock:
            if not self.started:
                return []
            origin = min(self.started.values())
            rows = []
            for step, start in sorted(self.started.items(), key=lambda item: item[1]):
                end, status = self.finished.get(step, (start, "running"))
                rows.append((step, start - origin, end - origin, status))
            return rows

    def max_concurrency(self) -> int:
        """Largest number of steps that were running at the same time."""
        points: list[tuple[float, int]] = []
        for _step, start, end, _status in self.spans():
            points.append((start, 1))
            points.append((end, -1))
        running = peak = 0
        for _time, delta in sorted(points, key=lambda p: (p[0], p[1])):
            running += delta
            peak = max(peak, running)
        return peak

    def render(self, width: int = 50) -> str:
        """One bar per step scaled to ``width`` characters."""
        spans = self.spans()
        if not spans:
            return "(no steps ran)"
        total = max(end for _s, _b, end, _st in spans) or 1e-9
        label = max(len(step) for step, *_ in spans)
        lines = []
        for step, start, end, status in spans:
            left = int(round(start / total * width))
            length = max(1, int(round((end - start) / total * width)))
            bar = " " * left + ("x" if status == "failed" else "#") * length
            lines.append(f"{step.ljust(label)} |{bar.ljust(width)}| {end - start:.3f}s {status}")
        return "\n".join(lines)

    def close(self) -> None:
        for sub in self._subs:
            sub.cancel()
        self._subs.clear()
