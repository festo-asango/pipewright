"""Statistics over past runs kept in a checkpoint directory.

Every run executed with ``run_dir`` stores its step outcomes in the run
manifest (see :mod:`.checkpoints`).  :class:`RunHistory` aggregates them per
pipeline and per step: success rates, duration percentiles, retry counts and
flaky steps (steps that both failed and succeeded recently).  The median
step durations feed the critical-path scheduling of
:class:`~.threaded.ThreadedExecutor`.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any, Iterable

from .checkpoints import RunStore
from .results import StepResult, StepStatus
