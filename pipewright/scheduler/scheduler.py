"""The tick-based scheduler loop.

Every *tick* the :class:`Scheduler` looks at each enabled, unpaused job,
collects the fire times that have come due since the previous tick and hands
runs to its :class:`~pipewright.scheduler.runner.Runner`.  Time comes from an
injectable :class:`~pipewright.scheduler.clock.Clock`, so a
:class:`~pipewright.scheduler.clock.FakeClock` lets tests and simulations run
through days of schedule instantly.

Misfires
--------
A fire time is *on time* when the tick that sees it happens within the job's
``misfire_grace`` (default: the scheduler's ``misfire_grace``) of it.  Older
fire times are *missed* and handled by the job's catch-up policy: ``skip``
reports them, ``run_once`` runs one catch-up for all of them, ``run_all``
replays each of them, oldest first.

Overlap
-------
At most ``job.max_concurrent`` runs of a job execute at once.  An on-time
run that would exceed the limit is skipped (``job.missed`` with reason
``overlap``); catch-up runs wait in a per-job backlog instead.

Events
------
Published on the scheduler's :class:`~pipewright.core.events.EventBus`:
``job.scheduled``, ``job.started``, ``job.finished``, ``job.failed``,
``job.missed``, plus ``job.added``, ``job.removed``, ``job.paused`` and
``job.resumed``.
"""

from __future__ import annotations

import collections
import dataclasses
import datetime as _dt
import logging
import threading
from typing import Any, Mapping

from ..core.context import RunContext
from ..core.errors import SchedulerError
from ..core.events import EventBus
from .clock import Clock, SystemClock
from .history import ExecutionHistory, ExecutionRecord
from .jobs import CatchUpPolicy, Job, JobState, RunStatus
from .runner import Execution, Runner, ThreadPoolRunner
from .schedules import Schedule
from .store import JobStore, MemoryJobStore

log = logging.getLogger(__name__)

_TINY = _dt.timedelta(microseconds=1)


@dataclasses.dataclass(frozen=True)
class PlannedRun:
    """A run the scheduler decided to start during a tick."""

    job: Job
    fire_time: _dt.datetime
    trigger: str


@dataclasses.dataclass
class _TickPlan:
    runs: list[PlannedRun] = dataclasses.field(default_factory=list)
    missed: list[tuple[Job, _dt.datetime, str]] = dataclasses.field(default_factory=list)
    events: list[tuple[str, dict[str, Any]]] = dataclasses.field(default_factory=list)
