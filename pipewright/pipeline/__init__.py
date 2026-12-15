"""Pipelines: model, configuration files, DAG planning and execution.

Typical use::

    from pipewright.pipeline import Pipeline, run_pipeline

    p = Pipeline("orders")
    p.source("raw", "csv", path="orders.csv")
    p.transform("paid", "filter", input="raw", where="status == 'paid'")
    p.sink("out", "jsonl", input="paid", path="out.jsonl")
    result = run_pipeline(p)
    print(result.summary())

or, from a file, ``run_pipeline("orders.toml", {"date": "2024-05-01"})``.

The pipeline model and the fluent builder are imported eagerly; everything
else (execution, caching, checkpoints, history, diagrams) is imported on
first attribute access, so ``import pipewright.pipeline`` stays cheap for
callers that only define or validate pipelines.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

# ``step`` is both a submodule and the decorator exported here; binding the
# decorator eagerly keeps ``pipewright.pipeline.step`` pointing at it.
from .builder import STEP_FUNCTIONS, StepFunction, StepHandle, register_function, resolve_function, step
from .model import Pipeline, PipelineSettings

_LAZY_EXPORTS: dict[str, tuple[str, ...]] = {
    "cache": ("CacheEntry", "CacheStats", "StepCache", "cache_key"),
    "checkpoints": ("RunCheckpoint", "RunStore"),
    "components": ("load_builtin_components", "resolve_component_class"),
    "conditions": ("Condition", "evaluate_condition"),
    "dag": ("DAG",),
    "diagram": ("to_dot", "to_mermaid", "to_text"),
    "diff": ("PipelineDiff", "diff_pipelines"),
    "events": (
        "ALL_EVENTS",
        "RUN_FINISHED",
        "RUN_STARTED",
        "STEP_FAILED",
        "STEP_FINISHED",
        "STEP_RETRY",
        "STEP_SKIPPED",
        "STEP_STARTED",
        "EventLog",
        "ProgressPrinter",
        "RunTimeline",
    ),
    "executor": ("EXECUTORS", "ExecutionOptions", "Executor", "SequentialExecutor", "get_executor"),
    "history": ("PipelineStats", "RunHistory", "StepStats"),
    "loader": ("dump_pipeline", "dumps_pipeline", "load_pipeline", "loads_pipeline", "pipeline_from_dict", "save_pipeline"),
    "params": ("ParamSpec", "parse_param_assignments", "resolve_params"),
    "planner": ("ExecutionPlan", "PlannedStep", "plan_pipeline"),
    "results": ("RunResult", "RunStatus", "StepResult", "StepStatus"),
    "retry": ("RetryExhausted", "RetryPolicy", "call_with_retry"),
    "runner": ("plan_run", "resume_pipeline", "run_pipeline"),
    "selection": ("Selection", "Selector", "select_steps"),
    "step": ("Step", "StepInput", "StepKind"),
    "threaded": ("ThreadedExecutor",),
    "timeouts": ("StepTimeout", "run_with_timeout"),
    "validation": ("Problem", "ValidationReport", "check_pipeline", "validate_pipeline"),
}

_MODULE_OF = {name: module for module, names in _LAZY_EXPORTS.items() for name in names}

__all__ = sorted(
    [
        "STEP_FUNCTIONS",
        "Pipeline",
        "PipelineSettings",
        "StepFunction",
        "StepHandle",
        "register_function",
        "resolve_function",
        "step",
        *_MODULE_OF,
    ]
)


def __getattr__(name: str) -> Any:
    module = _MODULE_OF.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
