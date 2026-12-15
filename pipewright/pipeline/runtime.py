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
