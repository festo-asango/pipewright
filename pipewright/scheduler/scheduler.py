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


def _iso(moment: _dt.datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


class Scheduler:
    """Coordinates a job store, a clock, a runner, history and events."""

    def __init__(
        self,
        store: JobStore | None = None,
        *,
        runner: Runner | None = None,
        clock: Clock | None = None,
        events: EventBus | None = None,
        history: ExecutionHistory | None = None,
        misfire_grace: float = 1.0,
        max_catch_up: int = 100,
        max_sleep: float = 60.0,
    ) -> None:
        if misfire_grace < 0:
            raise SchedulerError(f"misfire_grace must not be negative, got {misfire_grace}")
        if max_catch_up < 1:
            raise SchedulerError(f"max_catch_up must be at least 1, got {max_catch_up}")
        if max_sleep <= 0:
            raise SchedulerError(f"max_sleep must be positive, got {max_sleep}")
        self.store = store if store is not None else MemoryJobStore()
        self.clock = clock or (runner.clock if runner is not None else SystemClock())
        self.runner = runner if runner is not None else ThreadPoolRunner(clock=self.clock)
        self.runner.clock = self.clock
        self.events = events if events is not None else EventBus()
        self.history = history if history is not None else ExecutionHistory()
        self.misfire_grace = misfire_grace
        self.max_catch_up = max_catch_up
        self.max_sleep = max_sleep
        self._lock = threading.RLock()
        self._running: collections.Counter[str] = collections.Counter()
        self._backlog: dict[str, collections.deque[PlannedRun]] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- job management -------------------------------------------------------------

    def add_job(self, job: Job, *, replace: bool = False) -> Job:
        """Register ``job`` and compute its first fire time."""
        now = self.clock.now()
        if job.created_at is None:
            job = job.replace(created_at=now)
        with self._lock:
            if replace:
                self.store.upsert(job)
            else:
                self.store.add(job)
            state = self.store.load_state(job.id)
            state.next_fire = job.schedule.next_after(now)
            self.store.save_state(job.id, state)
        self._publish("job.added", self._job_payload(job))
        self._publish("job.scheduled", {**self._job_payload(job), "next_fire": _iso(state.next_fire)})
        return job

    def schedule(
        self,
        target: str,
        schedule: Schedule | str | Mapping[str, Any],
        *,
        id: str | None = None,
        **options: Any,
    ) -> Job:
        """Create and add a job in one call; returns the new job."""
        return self.add_job(Job.create(target, schedule, id=id, **options))

    def update_job(self, job_id: str, **changes: Any) -> Job:
        """Change job options; a new schedule or re-enabling recomputes the next fire."""
        with self._lock:
            old = self.store.get(job_id)
            job = old.replace(**changes)
            self.store.update(job)
            state = self.store.load_state(job_id)
            if "schedule" in changes or "timezone" in changes or (job.enabled and not old.enabled):
                state.next_fire = job.schedule.next_after(self.clock.now())
                self.store.save_state(job_id, state)
        self._publish("job.scheduled", {**self._job_payload(job), "next_fire": _iso(state.next_fire)})
        return job

    def remove_job(self, job_id: str) -> None:
        with self._lock:
            job = self.store.get(job_id)
            self.store.remove(job_id)
            self._backlog.pop(job_id, None)
        self._publish("job.removed", self._job_payload(job))

    def get_job(self, job_id: str) -> Job:
        return self.store.get(job_id)

    def jobs(self, *, enabled: bool | None = None) -> list[Job]:
        return self.store.list(enabled=enabled)

    def state(self, job_id: str) -> JobState:
        self.store.get(job_id)
        return self.store.load_state(job_id)

    def pause(self, job_id: str) -> None:
        """Stop firing ``job_id``; fire times while paused are not caught up."""
        with self._lock:
            job = self.store.get(job_id)
            state = self.store.load_state(job_id)
            state.paused = True
            self.store.save_state(job_id, state)
        self._publish("job.paused", self._job_payload(job))

    def resume(self, job_id: str) -> None:
        """Resume a paused job from its next fire time after now."""
        with self._lock:
            job = self.store.get(job_id)
            state = self.store.load_state(job_id)
            state.paused = False
            state.next_fire = job.schedule.next_after(self.clock.now())
            self.store.save_state(job_id, state)
        self._publish("job.resumed", self._job_payload(job))
        self._publish("job.scheduled", {**self._job_payload(job), "next_fire": _iso(state.next_fire)})

    def next_fire_time(self, job_id: str) -> _dt.datetime | None:
        return self.state(job_id).next_fire

    def running(self, job_id: str | None = None) -> int:
        with self._lock:
            return self._running[job_id] if job_id is not None else sum(self._running.values())

    def upcoming(self, limit: int = 10, *, after: _dt.datetime | None = None) -> list[tuple[_dt.datetime, Job]]:
        """The next ``limit`` fire times across all active jobs, in order."""
        start = after or self.clock.now()
        merged: list[tuple[_dt.datetime, Job]] = []
        for job in self.store.list(enabled=True):
            if self.store.load_state(job.id).paused:
                continue
            merged.extend((moment, job) for moment in job.schedule.iter_after(start, limit=limit))
        merged.sort(key=lambda pair: (pair[0], pair[1].id))
        return merged[:limit]

    # -- ticking ------------------------------------------------------------------------

    def _effective(self, job: Job, fire: _dt.datetime) -> _dt.datetime:
        return fire + job.jitter_for(fire)

    def _grace(self, job: Job) -> _dt.timedelta:
        seconds = job.misfire_grace if job.misfire_grace is not None else self.misfire_grace
        return _dt.timedelta(seconds=seconds)

    def _ensure_next(self, job: Job, state: JobState, now: _dt.datetime) -> None:
        if state.next_fire is not None:
            return
        # After a restart without persisted next fire: resume after the last
        # processed fire time (so the catch-up policy sees the downtime) or now.
        state.next_fire = job.schedule.next_after(state.last_fire or now)

    def _collect_due(self, job: Job, state: JobState, now: _dt.datetime) -> tuple[list[_dt.datetime], bool]:
        due: list[_dt.datetime] = []
        fire = state.next_fire
        truncated = False
        while fire is not None and self._effective(job, fire) <= now:
            if len(due) >= self.max_catch_up:
                truncated = True
                latest = job.schedule.previous_before(now + _TINY)
                while latest is not None and self._effective(job, latest) > now:
                    latest = job.schedule.previous_before(latest)
                if latest is not None and latest > due[-1]:
                    due.append(latest)
                fire = job.schedule.next_after(due[-1])
                break
            due.append(fire)
            fire = job.schedule.next_after(fire)
        state.next_fire = fire
        return due, truncated

    def _plan_job(self, job: Job, state: JobState, now: _dt.datetime, plan: _TickPlan) -> None:
        self._ensure_next(job, state, now)
        due, truncated = self._collect_due(job, state, now)
        if not due:
            return
        state.last_fire = due[-1]
        grace = self._grace(job)
        on_time = [t for t in due if now - self._effective(job, t) <= grace]
        missed = [t for t in due if now - self._effective(job, t) > grace]
        if truncated:
            plan.events.append(
                ("job.missed", {**self._job_payload(job), "reason": "backlog", "limit": self.max_catch_up})
            )
        if job.catch_up is CatchUpPolicy.RUN_ALL:
            plan.runs.extend(PlannedRun(job, t, "catch_up") for t in missed)
        elif job.catch_up is CatchUpPolicy.RUN_ONCE and missed and not on_time:
            plan.runs.append(PlannedRun(job, missed[-1], "catch_up"))
            plan.missed.extend((job, t, "coalesced") for t in missed[:-1])
        else:
            reason = "coalesced" if job.catch_up is CatchUpPolicy.RUN_ONCE else "misfire"
            plan.missed.extend((job, t, reason) for t in missed)
        plan.runs.extend(PlannedRun(job, t, "schedule") for t in on_time)
        plan.events.append(("job.scheduled", {**self._job_payload(job), "next_fire": _iso(state.next_fire)}))

    def tick(self, now: _dt.datetime | None = None) -> list[ExecutionRecord]:
        """Process everything due at ``now`` (default: the clock's time).

        Returns the execution records created during this tick (started,
        queued, skipped or missed).
        """
        now = now or self.clock.now()
        plan = _TickPlan()
        with self._lock:
            for job in self.store.list(enabled=True):
                state = self.store.load_state(job.id)
                if state.paused:
                    continue
                try:
                    self._plan_job(job, state, now, plan)
                except SchedulerError as exc:
                    log.error("cannot compute fire times for job %r: %s", job.id, exc)
                    state.last_error = str(exc)
                self.store.save_state(job.id, state)
        records = [self._record_missed(job, fire, reason) for job, fire, reason in plan.missed]
        for kind, payload in plan.events:
            self._publish(kind, payload)
        for planned in plan.runs:
            records.append(self._dispatch(planned))
        return records
