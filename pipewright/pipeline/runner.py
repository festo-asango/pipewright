"""High-level entry points: :func:`run_pipeline`, :func:`plan_run` and :func:`resume_pipeline`.

These functions wire the pieces together: load the pipeline (from a file or
a :class:`Pipeline`), import built-in components, validate, resolve
parameters, open the step cache and the run checkpoint store, plan, and
execute with the chosen executor.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..core.context import RunContext
from ..core.errors import ConfigError
from ..core.table import Table
from .cache import StepCache
from .checkpoints import RunCheckpoint, RunStore
from .components import load_builtin_components
from .executor import ExecutionOptions, Executor, get_executor
from .history import RunHistory
from .loader import load_pipeline
from .model import Pipeline
from .planner import ExecutionPlan, plan_pipeline
from .results import RunResult
from .threaded import ThreadedExecutor  # noqa: F401  (registers the "threaded" and "parallel" executors)
from .validation import validate_pipeline

PipelineLike = Pipeline | str | os.PathLike[str]


def resolve_pipeline(pipeline_or_path: PipelineLike, *, env: Mapping[str, str] | None = None) -> Pipeline:
    """Return the pipeline itself or load it from a TOML/JSON file."""
    if isinstance(pipeline_or_path, Pipeline):
        return pipeline_or_path
    if isinstance(pipeline_or_path, (str, os.PathLike)):
        return load_pipeline(pipeline_or_path, env=env, validate=False)
    raise ConfigError(f"expected a Pipeline or a path, got {type(pipeline_or_path).__name__}")


def _context(pipeline: Pipeline, ctx: RunContext | None, run_id: str | None) -> RunContext:
    if ctx is None:
        kwargs: dict[str, Any] = {}
        if pipeline.source_path:
            kwargs["workdir"] = Path(pipeline.source_path).parent
        if run_id:
            kwargs["run_id"] = run_id
        return RunContext(**kwargs)
    if run_id and ctx.run_id != run_id:
        return dataclasses.replace(ctx, run_id=run_id)
    return ctx


def _param_values(pipeline: Pipeline, params: Mapping[str, Any] | None, ctx: RunContext | None) -> dict[str, Any]:
    values = dict(params or {})
    if ctx is not None:
        for name in pipeline.params:
            if name not in values and name in ctx.params:
                values[name] = ctx.params[name]
    return values


def plan_run(
    pipeline_or_path: PipelineLike,
    params: Mapping[str, Any] | None = None,
    *,
    select: str | Iterable[str] | None = None,
    exclude: str | Iterable[str] | None = None,
    validate: bool = True,
) -> ExecutionPlan:
    """Plan without executing (a dry run); ``plan_run(...).describe()`` renders it."""
    load_builtin_components()
    pipeline = resolve_pipeline(pipeline_or_path)
    if validate:
        validate_pipeline(pipeline, load_components=False).raise_for_errors()
    return plan_pipeline(pipeline, params, select=select, exclude=exclude)


def run_pipeline(
    pipeline_or_path: PipelineLike,
    params: Mapping[str, Any] | None = None,
    *,
    executor: str | Executor = "sequential",
    max_workers: int = 4,
    cache_dir: str | os.PathLike[str] | None = None,
    run_dir: str | os.PathLike[str] | None = None,
    select: str | Iterable[str] | None = None,
    exclude: str | Iterable[str] | None = None,
    ctx: RunContext | None = None,
    fail_fast: bool | None = None,
    resume: str | None = None,
    force_resume: bool = False,
    inputs: Mapping[str, Table] | None = None,
    keep_outputs: bool = True,
    validate: bool = True,
) -> RunResult:
    """Run a pipeline and return its :class:`RunResult`.

    ``pipeline_or_path`` is a :class:`Pipeline` or a path to a pipeline
    file.  ``executor`` is ``"sequential"``, ``"threaded"`` (using
    ``max_workers`` threads) or an :class:`Executor` instance.  With
    ``cache_dir`` steps marked ``cache`` reuse earlier outputs; with
    ``run_dir`` completed step outputs are checkpointed so that
    ``resume=<run id>`` can continue a failed run.  ``select``/``exclude``
    take step selectors (see :mod:`.selection`), ``inputs`` supplies
    tables that replace the outputs of the named steps.

    Step failures do not raise: inspect ``result.status`` or call
    ``result.raise_for_status()``.  Invalid definitions, parameters or
    selections raise before anything runs.
    """
    load_builtin_components()
    pipeline = resolve_pipeline(pipeline_or_path)
    if validate:
        validate_pipeline(pipeline, load_components=False).raise_for_errors()
    provided = dict(inputs or {})
    for step_id in provided:
        pipeline.get(step_id)  # raises PipelineError (with a suggestion) for unknown ids

    checkpoint: RunCheckpoint | None = None
    completed: list[str] = []
    values = _param_values(pipeline, params, ctx)
    if resume is not None:
        if run_dir is None:
            raise ConfigError("resume requires run_dir", details={"run_id": resume})
        checkpoint = RunStore(run_dir).open(resume)
        checkpoint.verify(pipeline.fingerprint(), force=force_resume)
        if params is None:
            values = {**checkpoint.params, **values}
        completed = checkpoint.completed_steps()
    resolved = pipeline.resolve_params(values)
    run_ctx = _context(pipeline, ctx, resume)
    run_ctx.params.update(resolved)
    if checkpoint is None and run_dir is not None:
        checkpoint = RunStore(run_dir).create(run_ctx.run_id, pipeline=pipeline.name, fingerprint=pipeline.fingerprint(), params=resolved)
    elif checkpoint is not None:
        checkpoint.mark_running()

    plan = plan_pipeline(
        pipeline,
        resolved,
        select=select,
        exclude=exclude,
        completed=completed,
        provided=provided,
        resolved=True,
    )
    workers = pipeline.settings.max_workers or max_workers
    durations = RunHistory(run_dir).expected_durations(pipeline.name) if run_dir is not None else None
    runner = get_executor(executor, max_workers=workers, durations=durations)
    options = ExecutionOptions(
        fail_fast=fail_fast,
        cache=StepCache(cache_dir) if cache_dir is not None else None,
        checkpoint=checkpoint,
        provided=provided,
        keep_outputs=keep_outputs,
    )
    return runner.execute(plan, run_ctx, options)


def resume_pipeline(
    pipeline_or_path: PipelineLike,
    run_dir: str | os.PathLike[str],
    run_id: str | None = None,
    **kwargs: Any,
) -> RunResult:
    """Resume ``run_id`` (default: the latest failed run of the pipeline) from ``run_dir``."""
    pipeline = resolve_pipeline(pipeline_or_path)
    if run_id is None:
        latest = RunStore(run_dir).latest(pipeline.name, status="failed")
        if latest is None:
            raise ConfigError(f"no failed run of pipeline {pipeline.name!r} to resume in {run_dir}")
        run_id = latest.run_id
    return run_pipeline(pipeline, run_dir=run_dir, resume=run_id, **kwargs)
