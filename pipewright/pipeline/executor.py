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


class Executor(abc.ABC):
    """Base class of executors; see the module documentation."""

    name = ""

    def execute(self, plan: ExecutionPlan, ctx: RunContext | None = None, options: ExecutionOptions | None = None) -> RunResult:
        """Run every step the plan marks as runnable and return the result."""
        options = options or ExecutionOptions()
        if ctx is None:
            ctx = RunContext(params=dict(plan.params))
        fail_fast = plan.pipeline.settings.fail_fast if options.fail_fast is None else options.fail_fast
        events = RunEvents(
            ctx, plan.pipeline.name, inputs={step.id: [edge.step for edge in step.inputs] for step in plan.pipeline.steps}
        )
        state = RunState(plan, events, keep_outputs=options.keep_outputs)
        started = time.time()
        events.run_started(plan.to_run, mask_params(plan.params, plan.pipeline.params), executor=self.name)
        runner = StepRunner(
            plan,
            ctx,
            events,
            cache=options.cache,
            checkpoint=options.checkpoint,
            deadline=Deadline(plan.pipeline.settings.run_timeout),
            rng=options.rng,
        )
        error: str | None = None
        try:
            self._prepare(plan, state, options)
            self._run(plan, state, runner, ctx, fail_fast)
        except PipelineError as exc:
            error = exc.message
            for sid in plan.to_run:
                if not state.is_final(sid):
                    state.skip(sid, f"run aborted: {exc.message}")
        cancelled = ctx.cancel_token.cancelled
        result = RunResult(
            run_id=ctx.run_id,
            pipeline=plan.pipeline.name,
            status=RunStatus.FAILED if error else overall_status(state.results.values(), cancelled=cancelled),
            steps={sid: state.results[sid] for sid in plan.order if sid in state.results},
            params=mask_params(plan.params, plan.pipeline.params),
            outputs=dict(state.outputs),
            started_at=started,
            finished_at=time.time(),
            executor=self.name,
            error=error or (ctx.cancel_token.reason if cancelled else None) or state.stop_reason,
        )
        if options.checkpoint is not None:
            options.checkpoint.finish(result.status.value, error=result.error, results=result.steps.values())
        events.run_finished(result)
        return result

    def _prepare(self, plan: ExecutionPlan, state: RunState, options: ExecutionOptions) -> None:
        """Record plan-level skips and load reused outputs."""
        for planned in plan:
            if planned.skipped:
                state.skip(planned.id, planned.reason or "skipped")
            elif planned.reused:
                state.finish(*self._reuse(plan, planned.id, planned.reason or "", options))

    def _reuse(self, plan: ExecutionPlan, step_id: str, reason: str, options: ExecutionOptions) -> tuple[StepResult, Table | None]:
        step = plan.pipeline.get(step_id)
        if step_id in options.provided:
            table: Table | None = options.provided[step_id]
            restored_result = None
        elif options.checkpoint is not None:
            table = options.checkpoint.load_output(step_id)
            restored_result = options.checkpoint.load_result(step_id)
        else:
            raise PipelineError(f"no output available to reuse for step {step_id!r}", details={"step": step_id})
        result = StepResult(
            step_id,
            StepStatus.SUCCEEDED,
            kind=step.kind.value,
            component=step.component,
            restored=True,
            reason=reason,
            rows_out=None if table is None else len(table),
        )
        if restored_result is not None:
            result.attempts = restored_result.attempts
            result.rows_in = restored_result.rows_in
            result.rows_out = restored_result.rows_out
        return result, table

    def handle_outcome(self, state: RunState, outcome: StepOutcome, fail_fast: bool) -> None:
        """Record an outcome and stop the run if fail-fast demands it."""
        state.record(outcome)
        if outcome.result.failed and fail_fast:
            state.stop(outcome.result.step_id)

    def pre_start_reason(self, state: RunState, ctx: RunContext, step_id: str) -> tuple[str, StepStatus] | None:
        """Reason a step must not start (cancellation, fail-fast stop, blocked input)."""
        if ctx.cancel_token.cancelled:
            return f"run cancelled: {ctx.cancel_token.reason or 'cancelled'}", StepStatus.CANCELLED
        if state.stop_reason is not None:
            return state.stop_reason, StepStatus.SKIPPED
        blocked = state.blocked_by(step_id)
        if blocked is not None:
            return blocked, StepStatus.SKIPPED
        return None

    @abc.abstractmethod
    def _run(self, plan: ExecutionPlan, state: RunState, runner: StepRunner, ctx: RunContext, fail_fast: bool) -> None:
        """Start the runnable steps of ``plan``; must leave every one of them final."""


class SequentialExecutor(Executor):
    """Runs steps one at a time in topological order."""

    name = "sequential"

    def _run(self, plan: ExecutionPlan, state: RunState, runner: StepRunner, ctx: RunContext, fail_fast: bool) -> None:
        for step_id in plan.to_run:
            blocked = self.pre_start_reason(state, ctx, step_id)
            if blocked is not None:
                state.skip(step_id, blocked[0], status=blocked[1])
                continue
            self.handle_outcome(state, runner.run(step_id, state.inputs_for(step_id)), fail_fast)


#: Executor classes by name; :mod:`.threaded` adds ``threaded``.
EXECUTORS: dict[str, Callable[..., Executor]] = {"sequential": SequentialExecutor}


def register_executor(name: str, factory: Callable[..., Executor]) -> None:
    EXECUTORS[name.strip().lower()] = factory


def get_executor(executor: str | Executor = "sequential", **kwargs: Any) -> Executor:
    """Instantiate an executor by name (keyword arguments it does not accept are ignored)."""
    if isinstance(executor, Executor):
        return executor
    key = str(executor).strip().lower()
    factory = EXECUTORS.get(key)
    if factory is None:
        hint = suggest(key, EXECUTORS)
        message = f"unknown executor {executor!r}; expected one of {', '.join(sorted(EXECUTORS))}"
        if hint:
            message += f" (did you mean {hint!r}?)"
        raise ConfigError(message, details={"executor": executor})
    accepted = inspect.signature(factory).parameters
    if not any(p.kind is p.VAR_KEYWORD for p in accepted.values()):
        kwargs = {k: v for k, v in kwargs.items() if k in accepted}
    return factory(**kwargs)
