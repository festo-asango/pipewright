"""Concurrent execution of independent steps on a thread pool.

:class:`ThreadedExecutor` keeps up to ``max_workers`` steps running.  A step
is submitted as soon as every upstream step has finished.  Among ready steps
the one with the longest expected remaining path to the end of the pipeline
goes first when step ``durations`` are known (critical-path scheduling, see
:class:`~.history.RunHistory`); otherwise the earlier one in topological
order goes first.  Steps already running when the run stops
(fail-fast or cancellation) are allowed to finish because Python threads
cannot be interrupted; only steps that have not started are skipped.
"""

from __future__ import annotations

import concurrent.futures as cf
import time
from typing import Mapping
from ..core.context import RunContext
from ..core.errors import ConfigError, PipelineError
from .executor import Executor, RunState, register_executor
from .planner import ExecutionPlan
from .results import StepResult, StepStatus
from .runtime import StepOutcome, StepRunner, error_text


class ThreadedExecutor(Executor):
    """Runs independent steps in parallel threads, honouring dependencies."""

    name = "threaded"

    def __init__(
        self,
        max_workers: int = 4,
        *,
        durations: Mapping[str, float] | None = None,
        poll_interval: float = 0.05,
    ) -> None:
        if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
            raise ConfigError(f"max_workers must be a positive integer, got {max_workers!r}", details={"max_workers": max_workers})
        self.max_workers = max_workers
        self.durations = dict(durations or {})
        self.poll_interval = poll_interval

    def priorities(self, plan: ExecutionPlan) -> dict[str, float]:
        """Expected time from the start of each step to the end of the run.

        Steps without a recorded duration count as the median known one.
        """
        if not self.durations:
            return {}
        known = sorted(self.durations.values())
        fallback = known[len(known) // 2]
        remaining: dict[str, float] = {}
        for step_id in reversed(plan.order):
            tail = max((remaining[d] for d in plan.dag.downstream(step_id)), default=0.0)
            remaining[step_id] = self.durations.get(step_id, fallback) + tail
        return remaining

    def _run(self, plan: ExecutionPlan, state: RunState, runner: StepRunner, ctx: RunContext, fail_fast: bool) -> None:
        pending = list(plan.to_run)
        priority = self.priorities(plan)
        if priority:
            pending.sort(key=lambda step_id: -priority[step_id])
        running: dict[cf.Future[StepOutcome], str] = {}
        workers = min(self.max_workers, plan.pipeline.settings.max_workers or self.max_workers)
        with cf.ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"pipewright-{plan.pipeline.name}") as pool:
            while pending or running:
                progressed = self._schedule(plan, state, runner, ctx, pool, pending, running, workers)
                if not running:
                    if pending and not progressed:
                        raise PipelineError(
                            f"scheduler stalled with {len(pending)} step(s) waiting: {', '.join(pending)}",
                            details={"pending": list(pending)},
                        )
                    continue
                done, _ = cf.wait(running, timeout=self.poll_interval, return_when=cf.FIRST_COMPLETED)
                for future in done:
                    step_id = running.pop(future)
                    self.handle_outcome(state, self._outcome(runner, step_id, future), fail_fast)

    def _schedule(
        self,
        plan: ExecutionPlan,
        state: RunState,
        runner: StepRunner,
        ctx: RunContext,
        pool: cf.ThreadPoolExecutor,
        pending: list[str],
        running: dict[cf.Future[StepOutcome], str],
        workers: int,
    ) -> bool:
        """Start (or skip) every pending step whose inputs are final; True if anything changed."""
        progressed = False
        for step_id in list(pending):
            upstream = plan.dag.upstream(step_id)
            if not all(state.is_final(u) for u in upstream):
                continue
            blocked = self.pre_start_reason(state, ctx, step_id)
            if blocked is not None:
                pending.remove(step_id)
                state.skip(step_id, blocked[0], status=blocked[1])
                progressed = True
                continue
            if len(running) >= workers:
                break
            pending.remove(step_id)
            future = pool.submit(runner.run, step_id, state.inputs_for(step_id))
            running[future] = step_id
            progressed = True
        return progressed

    @staticmethod
    def _outcome(runner: StepRunner, step_id: str, future: cf.Future[StepOutcome]) -> StepOutcome:
        try:
            return future.result()
        except BaseException as exc:  # noqa: BLE001 - the runner should not raise, but never lose a step
            step = runner.plan.pipeline.get(step_id)
            now = time.time()
            result = StepResult(
                step_id,
                StepStatus.FAILED,
                kind=step.kind.value,
                component=step.component,
                attempts=1,
                started_at=now,
                finished_at=now,
                error=error_text(exc),
                error_type=type(exc).__name__,
            )
            runner.events.step_finished(result)
            return StepOutcome(result, None)

    def __repr__(self) -> str:
        return f"ThreadedExecutor(max_workers={self.max_workers})"


register_executor("threaded", ThreadedExecutor)
register_executor("parallel", ThreadedExecutor)
