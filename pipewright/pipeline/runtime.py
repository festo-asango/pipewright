"""Running a single planned step: options, caching, retries, timeouts, events.

:class:`StepRunner` is shared by all executors.  For one step it

1. substitutes run parameters into the effective options,
2. builds the component from the registries,
3. answers from the step cache when caching is enabled and the key matches,
4. otherwise executes the component under the retry policy, each attempt
   bounded by the step timeout (capped by the run deadline),
5. stores the output in the cache and the run checkpoint, and
6. publishes ``step.*`` events and records metrics.

It never raises for step failures; the outcome is described by the returned
:class:`StepResult`.
"""

from __future__ import annotations

import dataclasses
import logging
import random
import time
from typing import TYPE_CHECKING, Any, Mapping

from ..core.context import RunContext
from ..core.errors import Cancelled, PipelineError, PipewrightError, StepFailed
from ..core.table import Table
from .components import ComponentOutput, build_component, execute_component
from .events import RunEvents
from .params import substitute_options
from .planner import ExecutionPlan
from .results import StepResult, StepStatus
from .retry import RetryExhausted, call_with_retry
from .timeouts import Deadline, StepTimeout, run_with_timeout

if TYPE_CHECKING:  # optional collaborators, passed in by the caller
    from .cache import StepCache
    from .checkpoints import RunCheckpoint


log = logging.getLogger("pipewright.pipeline")


@dataclasses.dataclass
class StepOutcome:
    """Result of running one step plus the table it produced."""

    result: StepResult
    output: Table | None = None


def error_text(exc: BaseException) -> str:
    """Concise message for results and events."""
    if isinstance(exc, StepTimeout):
        return f"timed out after {exc.timeout:g}s"
    if isinstance(exc, StepFailed) and exc.cause is not None:
        return error_text(exc.cause)
    if isinstance(exc, PipewrightError):
        return exc.message
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


class StepRunner:
    """Executes individual steps of an :class:`ExecutionPlan`."""

    def __init__(
        self,
        plan: ExecutionPlan,
        ctx: RunContext,
        events: RunEvents,
        *,
        cache: StepCache | None = None,
        checkpoint: RunCheckpoint | None = None,
        deadline: Deadline | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.plan = plan
        self.ctx = ctx
        self.events = events
        self.cache = cache
        self.checkpoint = checkpoint
        self.deadline = deadline or Deadline(None)
        self.rng = rng

    def run(self, step_id: str, tables: Mapping[str, Table]) -> StepOutcome:
        """Run ``step_id`` with the outputs of its upstream steps."""
        step = self.plan.pipeline.get(step_id)
        planned = self.plan[step_id]
        result = StepResult(step_id, StepStatus.RUNNING, kind=step.kind.value, component=step.component)
        result.started_at = time.time()
        clock = time.perf_counter()
        step_ctx = self.ctx.child(step_id)
        output: ComponentOutput | None = None
        self.events.step_started(step_id, kind=step.kind.value, component=step.component)
        try:
            self.ctx.check_cancelled()
            if self.deadline.expired:
                raise StepTimeout(step_id, self.deadline.seconds or 0.0)
            inputs = {u: tables[u] for u in step.input_ids if u in tables}
            missing = [u for u in step.input_ids if u not in inputs]
            if missing:
                raise PipelineError(
                    f"step {step_id!r}: no output available from input step {missing[0]!r}",
                    details={"step": step_id, "input": missing[0]},
                )
            if step.inputs:
                result.rows_in = sum(len(t) for t in inputs.values())
            options = substitute_options(self.plan.pipeline.effective_options(step), self.plan.params, step=step_id)
            built = build_component(step, options)
            key = None
            if self.cache is not None and planned.cache:
                key = self.cache.key_for(step, options, inputs, workdir=self.ctx.workdir)
                result.cache_key = key
                hit = self.cache.get(key)
                if hit is not None:
                    output = ComponentOutput(hit)
                    result.cached = True
            if output is None:
                output = self._execute(step_id, built, inputs, step_ctx, result)
                if key is not None and output.table is not None:
                    self.cache.put(key, output.table, step=step_id)  # type: ignore[union-attr]
            result.status = StepStatus.SUCCEEDED
            result.warnings = list(output.warnings)
            if output.rows_written is not None:
                result.rows_out = output.rows_written
            elif output.table is not None:
                result.rows_out = len(output.table)
            if output.write_result is not None:
                result.metadata["target"] = output.write_result.target
                if output.write_result.bytes_written is not None:
                    result.metadata["bytes_written"] = output.write_result.bytes_written
        except Cancelled as exc:
            result.status = StepStatus.CANCELLED
            result.reason = exc.message
        except RetryExhausted as exc:
            self._fail(result, exc.last_error, exc.attempts)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a result
            self._fail(result, exc, max(result.attempts, 1))
        result.finished_at = time.time()
        result.duration = time.perf_counter() - clock
        self._record(result)
        table = output.table if output is not None and result.ok else None
        if result.ok and self.checkpoint is not None:
            try:
                self.checkpoint.save_step(result, table)
            except (OSError, PipelineError) as exc:
                result.warnings.append(f"checkpoint not saved: {exc}")
        self.events.step_finished(result)
        return StepOutcome(result, table)

    def _execute(self, step_id: str, built: Any, inputs: Mapping[str, Table], step_ctx: RunContext, result: StepResult) -> ComponentOutput:
        planned = self.plan[step_id]

        def attempt(number: int) -> ComponentOutput:
            result.attempts = number
            self.ctx.check_cancelled()
            timeout = self.deadline.cap(planned.timeout)
            return run_with_timeout(lambda: execute_component(built, inputs, step_ctx), timeout, step=step_id)

        def on_retry(number: int, error: BaseException, delay: float) -> None:
            log.warning("step %s attempt %d failed: %s; retrying in %.2fs", step_id, number, error, delay)
            self.ctx.metrics.incr("pipeline.retries")
            self.events.step_retry(step_id, number, error, delay)

        output, attempts = call_with_retry(
            attempt,
            planned.retry,
            on_retry=on_retry,
            cancel_token=self.ctx.cancel_token,
            rng=self.rng,
        )
        result.attempts = attempts
        return output

    def _fail(self, result: StepResult, exc: BaseException, attempts: int) -> None:
        if isinstance(exc, Cancelled):
            result.status = StepStatus.CANCELLED
            result.reason = exc.message
            return
        result.status = StepStatus.FAILED
        result.attempts = attempts
        result.error = error_text(exc)
        result.error_type = type(exc).__name__
        log.error("step %s failed after %d attempt(s): %s", result.step_id, attempts, result.error)

    def _record(self, result: StepResult) -> None:
        metrics = self.ctx.metrics
        metrics.incr(f"pipeline.steps.{result.status.value}")
        metrics.observe(f"pipeline.step.{result.step_id}", result.duration)
        if result.cached:
            metrics.incr("pipeline.cache.hits")
        if result.rows_out is not None:
            metrics.incr("pipeline.rows_out", result.rows_out)
