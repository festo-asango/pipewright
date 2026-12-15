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
