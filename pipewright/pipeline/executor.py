"""Executors: turning an :class:`ExecutionPlan` into a :class:`RunResult`.

:class:`Executor` implements everything that does not depend on scheduling
(publishing ``run.*`` events, recording skipped and reused steps, applying
fail-fast and building the result).  Subclasses only decide *when* each
runnable step starts: :class:`SequentialExecutor` runs them one by one in
topological order; :class:`~.threaded.ThreadedExecutor` runs independent
steps concurrently.

Failure handling: with ``fail_fast`` the first failed step stops the run and
every step that has not started is skipped.  Otherwise only the steps
downstream of a failure are skipped and independent branches continue.
Cancelling ``ctx.cancel_token`` marks every step that has not started as
cancelled.
"""

from __future__ import annotations

import abc
import dataclasses
import inspect
import random
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Mapping

from ..core.context import RunContext
from ..core.errors import ConfigError, PipelineError, suggest
from ..core.table import Table
from .events import RunEvents
from .params import mask_params
from .planner import ExecutionPlan
from .results import RunResult, RunStatus, StepResult, StepStatus, overall_status
from .runtime import StepOutcome, StepRunner
from .timeouts import Deadline

if TYPE_CHECKING:  # optional collaborators, passed in by the caller
    from .cache import StepCache
    from .checkpoints import RunCheckpoint


@dataclasses.dataclass
class ExecutionOptions:
    """Knobs shared by all executors.

    ``fail_fast`` of ``None`` uses the pipeline's ``settings.fail_fast``.
    ``provided`` supplies output tables for steps the plan marks as reused.
    With ``keep_outputs=False`` intermediate tables are released as soon as
    all their consumers finished; only outputs of leaf steps are returned.
    """

    fail_fast: bool | None = None
    cache: StepCache | None = None
    checkpoint: RunCheckpoint | None = None
    provided: Mapping[str, Table] = dataclasses.field(default_factory=dict)
    keep_outputs: bool = True
    rng: random.Random | None = None


class RunState:
    """Thread-safe bookkeeping of results and outputs during one run."""

    def __init__(self, plan: ExecutionPlan, events: RunEvents, *, keep_outputs: bool = True) -> None:
        self.plan = plan
        self.events = events
        self.keep_outputs = keep_outputs
        self.results: dict[str, StepResult] = {}
        self.outputs: dict[str, Table] = {}
        self.stopped_by: str | None = None
        self._lock = threading.RLock()

    def is_final(self, step_id: str) -> bool:
        with self._lock:
            result = self.results.get(step_id)
            return result is not None and result.status.is_final

    def blocked_by(self, step_id: str) -> str | None:
        """Why ``step_id`` cannot run because of an upstream step, if it cannot."""
        with self._lock:
            for upstream in self.plan.dag.upstream(step_id):
                result = self.results.get(upstream)
                if result is None:
                    continue
                if result.status is StepStatus.FAILED:
                    return f"upstream step {upstream!r} failed"
                if result.status is StepStatus.CANCELLED:
                    return f"upstream step {upstream!r} was cancelled"
                if result.status is StepStatus.SKIPPED:
                    return f"upstream step {upstream!r} was skipped"
                if upstream not in self.outputs and result.ok:
                    return f"upstream step {upstream!r} produced no output"
            return None

    def inputs_for(self, step_id: str) -> dict[str, Table]:
        with self._lock:
            return {u: self.outputs[u] for u in self.plan.dag.upstream(step_id) if u in self.outputs}

    def finish(self, result: StepResult, output: Table | None = None, *, publish: bool = True) -> None:
        with self._lock:
            self.results[result.step_id] = result
            if output is not None:
                self.outputs[result.step_id] = output
            if not self.keep_outputs:
                self._release(result.step_id)
        if publish:
            self.events.step_finished(result)

    def record(self, outcome: StepOutcome) -> None:
        """Store the outcome of a step the runner executed (events already sent)."""
        self.finish(outcome.result, outcome.output, publish=False)

    def skip(self, step_id: str, reason: str, *, status: StepStatus = StepStatus.SKIPPED) -> StepResult:
        step = self.plan.pipeline.get(step_id)
        result = StepResult(step_id, status, kind=step.kind.value, component=step.component, reason=reason)
        self.finish(result)
        return result

    def stop(self, step_id: str) -> None:
        with self._lock:
            if self.stopped_by is None:
                self.stopped_by = step_id

    @property
    def stop_reason(self) -> str | None:
        return None if self.stopped_by is None else f"run stopped after step {self.stopped_by!r} failed"

    def _release(self, step_id: str) -> None:
        dag = self.plan.dag
        for upstream in dag.upstream(step_id):
            consumers = dag.downstream(upstream)
            if upstream in self.outputs and all(self._final(c) for c in consumers):
                del self.outputs[upstream]

    def _final(self, step_id: str) -> bool:
        result = self.results.get(step_id)
        return result is not None and result.status.is_final
