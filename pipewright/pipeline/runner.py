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
