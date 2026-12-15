"""Execution planning: what will run, in which order, and what is skipped.

:func:`plan_pipeline` resolves parameters, orders the steps, applies the
selection, evaluates run conditions and decides for every step whether it
will **run**, be **skipped** (with the reason) or **reuse** an output that
already exists (a checkpoint of an earlier attempt or a table supplied by
the caller).  Skipping propagates: a step whose input is skipped is skipped
too.  :meth:`ExecutionPlan.describe` renders the plan for dry runs.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Iterable, Mapping

from ..core.errors import PipelineError
from .conditions import evaluate_condition
from .dag import DAG
from .model import Pipeline
from .params import mask_params
from .retry import RetryPolicy
from .selection import Selection, select_steps
from .step import Step

RUN = "run"
SKIP = "skip"
REUSE = "reuse"

NOT_SELECTED = "not selected"
DISABLED = "disabled"
FROM_CHECKPOINT = "completed in an earlier attempt"
PROVIDED = "output supplied by the caller"


@dataclasses.dataclass(frozen=True)
class PlannedStep:
    """The plan for one step."""

    id: str
    kind: str
    component: str
    action: str
    reason: str | None = None
    level: int | None = None
    upstream: tuple[str, ...] = ()
    cache: bool = False
    retry: RetryPolicy | None = None
    timeout: float | None = None
    condition: str | None = None
    tags: tuple[str, ...] = ()

    @property
    def will_run(self) -> bool:
        return self.action == RUN

    @property
    def skipped(self) -> bool:
        return self.action == SKIP

    @property
    def reused(self) -> bool:
        return self.action == REUSE

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "component": self.component,
            "action": self.action,
            "upstream": list(self.upstream),
        }
        if self.reason:
            data["reason"] = self.reason
        if self.level is not None:
            data["level"] = self.level
        if self.cache:
            data["cache"] = True
        if self.retry is not None and self.retry.enabled:
            data["retry"] = self.retry.to_dict()
        if self.timeout is not None:
            data["timeout"] = self.timeout
        if self.condition:
            data["condition"] = self.condition
        if self.tags:
            data["tags"] = list(self.tags)
        return data


@dataclasses.dataclass
class ExecutionPlan:
    """Ordered decisions for every step of a pipeline run."""

    pipeline: Pipeline
    params: dict[str, Any]
    order: list[str]
    levels: list[list[str]]
    steps: dict[str, PlannedStep]
    selection: Selection
    dag: DAG

    def __getitem__(self, step_id: str) -> PlannedStep:
        return self.steps[step_id]

    def __iter__(self):  # type: ignore[no-untyped-def]
        return (self.steps[sid] for sid in self.order)

    @property
    def to_run(self) -> list[str]:
        return [sid for sid in self.order if self.steps[sid].will_run]

    @property
    def reused(self) -> list[str]:
        return [sid for sid in self.order if self.steps[sid].reused]

    @property
    def skipped(self) -> dict[str, str]:
        return {sid: self.steps[sid].reason or "" for sid in self.order if self.steps[sid].skipped}

    @property
    def is_empty(self) -> bool:
        return not self.to_run

    def to_dict(self) -> dict[str, Any]:
        return {
            "pipeline": self.pipeline.name,
            "params": {k: str(v) if v is not None else None for k, v in mask_params(self.params, self.pipeline.params).items()},
            "order": list(self.order),
            "levels": [list(level) for level in self.levels],
            "steps": [self.steps[sid].to_dict() for sid in self.order],
        }

    def describe(self) -> str:
        """Dry-run description: parameters, levels of steps to run, and skipped steps."""
        counts = f"{len(self.to_run)} to run"
        if self.reused:
            counts += f", {len(self.reused)} reused"
        if self.skipped:
            counts += f", {len(self.skipped)} skipped"
        lines = [f"plan for pipeline {self.pipeline.name!r} ({len(self.order)} steps: {counts})"]
        shown = mask_params(self.params, self.pipeline.params)
        if shown:
            lines.append("parameters: " + ", ".join(f"{k}={v!r}" for k, v in shown.items()))
        width = max((len(sid) for sid in self.order), default=0)
        for number, level in enumerate(self.levels, start=1):
            lines.append(f"level {number}:")
            for sid in level:
                planned = self.steps[sid]
                notes = []
                if planned.reused:
                    notes.append(f"reuse: {planned.reason}")
                if planned.cache:
                    notes.append("cached")
                if planned.retry is not None and planned.retry.enabled:
                    notes.append(planned.retry.describe())
                if planned.timeout is not None:
                    notes.append(f"timeout {planned.timeout:g}s")
                if planned.upstream:
                    notes.append("after " + ", ".join(planned.upstream))
                suffix = f"  ({'; '.join(notes)})" if notes else ""
                lines.append(f"  {sid.ljust(width)}  {planned.kind} {planned.component}{suffix}")
        if self.skipped:
            lines.append("skipped:")
            for sid, reason in self.skipped.items():
                lines.append(f"  {sid.ljust(width)}  {reason}")
        if self.is_empty:
            lines.append("nothing to run")
        return "\n".join(lines)


def plan_pipeline(
    pipeline: Pipeline,
    params: Mapping[str, Any] | None = None,
    *,
    select: str | Iterable[str] | None = None,
    exclude: str | Iterable[str] | None = None,
    completed: Iterable[str] = (),
    provided: Iterable[str] = (),
    resolved: bool = False,
) -> ExecutionPlan:
    """Build the :class:`ExecutionPlan` for one run.

    ``params`` are validated and completed with defaults unless
    ``resolved`` says they already are.  ``completed`` names steps restored
    from a checkpoint and ``provided`` steps whose output the caller
    supplies; both are reused instead of run.

    Raises :class:`PipelineError` when a selected step needs the output of a
    step that is neither selected nor available, and
    :class:`~pipewright.core.errors.CycleError` for cyclic pipelines.
    """
    values = dict(params or {}) if resolved else pipeline.resolve_params(params)
    dag = pipeline.dag()
    order = dag.topological_order()
    steps = {s.id: s for s in pipeline.steps}
    selection = select_steps(steps, dag, select, exclude)
    done = set(completed)
    given = set(provided)
    actions: dict[str, tuple[str, str | None]] = {}
    missing: dict[str, list[str]] = {}

    for sid in order:
        step = steps[sid]
        if sid in given:
            actions[sid] = (REUSE, PROVIDED)
        elif sid not in selection:
            actions[sid] = (SKIP, NOT_SELECTED)
        elif not step.enabled:
            actions[sid] = (SKIP, DISABLED)
        elif sid in done:
            actions[sid] = (REUSE, FROM_CHECKPOINT)
        elif step.condition and not evaluate_condition(step.condition, values, step=sid):
            actions[sid] = (SKIP, f"condition {step.condition!r} is false")
        else:
            actions[sid] = _upstream_action(step, actions, done, missing)

    if missing:
        sid, gaps = next(iter(missing.items()))
        names = ", ".join(repr(g) for g in gaps)
        raise PipelineError(
            f"step {sid!r} needs the output of {names}, which is not selected; "
            f"select '+{sid}' to include its upstream steps",
            details={"step": sid, "missing": gaps, "all_missing": missing},
        )

    active = [sid for sid in order if actions[sid][0] != SKIP]
    levels = dag.subgraph(active).levels()
    level_of = {sid: number for number, level in enumerate(levels) for sid in level}
    planned = {sid: _planned(pipeline, steps[sid], actions[sid], level_of.get(sid)) for sid in order}
    return ExecutionPlan(pipeline, values, order, levels, planned, selection, dag)


def _upstream_action(
    step: Step,
    actions: dict[str, tuple[str, str | None]],
    done: set[str],
    missing: dict[str, list[str]],
) -> tuple[str, str | None]:
    for upstream in step.input_ids:
        action, reason = actions[upstream]
        if action != SKIP:
            continue
        if reason == NOT_SELECTED:
            if upstream in done:
                actions[upstream] = (REUSE, FROM_CHECKPOINT)
                continue
            missing.setdefault(step.id, []).append(upstream)
            continue
        return SKIP, f"upstream step {upstream!r} is skipped"
    return RUN, None


def _planned(pipeline: Pipeline, step: Step, decision: tuple[str, str | None], level: int | None) -> PlannedStep:
    action, reason = decision
    return PlannedStep(
        id=step.id,
        kind=step.kind.value,
        component=step.component,
        action=action,
        reason=reason,
        level=level,
        upstream=tuple(step.input_ids),
        cache=pipeline.cache_enabled(step),
        retry=pipeline.effective_retry(step),
        timeout=pipeline.effective_timeout(step),
        condition=step.condition,
        tags=step.tags,
    )
