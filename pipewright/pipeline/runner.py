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
