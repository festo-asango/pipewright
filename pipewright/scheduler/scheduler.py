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

    def run_now(self, job_id: str, *, params: Mapping[str, Any] | None = None) -> ExecutionRecord:
        """Run a job immediately, outside its schedule (still overlap-limited)."""
        job = self.store.get(job_id)
        if params:
            job = job.replace(params={**job.params, **params})
        return self._dispatch(PlannedRun(job, self.clock.now(), "manual"))

    # -- dispatch ------------------------------------------------------------------------

    def _record_missed(self, job: Job, fire: _dt.datetime, reason: str) -> ExecutionRecord:
        record = ExecutionRecord(job_id=job.id, scheduled_for=fire, status=RunStatus.MISSED, trigger="schedule")
        record.details["reason"] = reason
        self.history.add(record)
        self._update_state(job.id, lambda state: state.record_result(RunStatus.MISSED, None, f"missed: {reason}"))
        self._publish("job.missed", {**self._job_payload(job), "scheduled_for": _iso(fire), "reason": reason})
        return record

    def _dispatch(self, planned: PlannedRun) -> ExecutionRecord:
        job = planned.job
        record = ExecutionRecord(job_id=job.id, scheduled_for=planned.fire_time, trigger=planned.trigger)
        with self._lock:
            busy = self._running[job.id] >= job.max_concurrent
            if busy and planned.trigger == "catch_up":
                self._backlog.setdefault(job.id, collections.deque()).append(planned)
                record.details["queued"] = True
                return record
            if not busy:
                self._running[job.id] += 1
        if busy:
            record.status = RunStatus.SKIPPED
            record.error = f"job already has {job.max_concurrent} run(s) in progress"
            record.details["reason"] = "overlap"
            self.history.add(record)
            self._update_state(job.id, lambda state: state.record_result(RunStatus.SKIPPED, None, record.error))
            self._publish(
                "job.missed",
                {**self._job_payload(job), "scheduled_for": _iso(planned.fire_time), "reason": "overlap"},
            )
            return record
        self.history.add(record)
        ctx = RunContext(run_id=record.run_id, params=dict(job.params), events=self.events)
        ctx.state.update({"job_id": job.id, "scheduled_for": planned.fire_time, "trigger": planned.trigger})
        execution = Execution(job, record, ctx, on_start=self._on_start, on_finish=self._on_finish)
        try:
            self.runner.submit(execution)
        except SchedulerError as exc:
            with self._lock:
                self._running[job.id] -= 1
            record.status = RunStatus.FAILED
            record.error = f"could not submit run: {exc}"
            self._on_finish_state(execution)
        return record

    def _on_start(self, execution: Execution) -> None:
        record = execution.record
        self._update_state(record.job_id, lambda state: setattr(state, "last_started", record.started_at))
        self._publish("job.started", self._run_payload(execution))

    def _on_finish(self, execution: Execution) -> None:
        job_id = execution.job.id
        with self._lock:
            self._running[job_id] -= 1
            if self._running[job_id] <= 0:
                del self._running[job_id]
        self._on_finish_state(execution)
        record = execution.record
        payload = {**self._run_payload(execution), "status": record.status.value, "duration": record.duration}
        if record.status is RunStatus.SUCCESS:
            self._publish("job.finished", payload)
        else:
            self._publish("job.failed", {**payload, "error": record.error})
        self._drain_backlog(job_id)

    def _on_finish_state(self, execution: Execution) -> None:
        record = execution.record
        self._update_state(
            record.job_id, lambda state: state.record_result(record.status, record.finished_at, record.error)
        )

    def _drain_backlog(self, job_id: str) -> None:
        with self._lock:
            queue = self._backlog.get(job_id)
            if not queue or self._running[job_id] >= queue[0].job.max_concurrent:
                return
            planned = queue.popleft()
            if not queue:
                del self._backlog[job_id]
        if job_id in self.store:
            self._dispatch(planned)

    def _update_state(self, job_id: str, change: Any) -> None:
        with self._lock:
            if job_id not in self.store:
                return
            state = self.store.load_state(job_id)
            change(state)
            self.store.save_state(job_id, state)

    # -- events -------------------------------------------------------------------------

    def _publish(self, kind: str, payload: dict[str, Any]) -> None:
        self.events.publish(kind, payload)

    @staticmethod
    def _job_payload(job: Job) -> dict[str, Any]:
        return {"job_id": job.id, "job_name": job.name, "target": job.target}

    def _run_payload(self, execution: Execution) -> dict[str, Any]:
        record = execution.record
        return {
            **self._job_payload(execution.job),
            "run_id": record.run_id,
            "scheduled_for": _iso(record.scheduled_for),
            "started_at": _iso(record.started_at),
            "trigger": record.trigger,
        }

    # -- loop -----------------------------------------------------------------------------

    def next_wakeup(self) -> _dt.datetime | None:
        """Earliest effective fire time over all active jobs."""
        earliest: _dt.datetime | None = None
        with self._lock:
            for job in self.store.list(enabled=True):
                state = self.store.load_state(job.id)
                if state.paused or state.next_fire is None:
                    continue
                moment = self._effective(job, state.next_fire)
                if earliest is None or moment < earliest:
                    earliest = moment
        return earliest

    def run(self, *, until: _dt.datetime | None = None, max_ticks: int | None = None) -> int:
        """Tick repeatedly, sleeping until the next fire time between ticks.

        Stops when :meth:`stop` is called, when the clock passes ``until`` or
        after ``max_ticks`` ticks.  Returns the number of ticks performed.
        """
        self._stop.clear()
        ticks = 0
        while not self._stop.is_set():
            now = self.clock.now()
            if until is not None and now > until:
                break
            self.tick(now)
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            wake = self.next_wakeup()
            delay = self.max_sleep if wake is None else min(self.max_sleep, (wake - now).total_seconds())
            if until is not None:
                remaining = (until - now).total_seconds()
                if remaining <= 0:
                    break
                delay = min(delay, remaining)
            if self.clock.sleep(max(delay, 0.001), self._stop):
                break
        return ticks

    def start(self) -> None:
        """Run the loop in a background daemon thread."""
        if self._thread is not None and self._thread.is_alive():
            raise SchedulerError("scheduler is already running")
        self._stop.clear()
        self._thread = threading.Thread(target=self.run, name="pipewright-scheduler", daemon=True)
        self._thread.start()

    def stop(self, *, wait: bool = True, timeout: float | None = None) -> None:
        """Stop the loop and shut the runner down."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout if wait else 0)
            self._thread = None
        self.runner.shutdown(wait=wait)

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def __enter__(self) -> "Scheduler":
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def status(self) -> list[dict[str, Any]]:
        """One summary dictionary per job, for dashboards and the CLI."""
        rows = []
        for job in self.store.list():
            state = self.store.load_state(job.id)
            rows.append(
                {
                    "id": job.id,
                    "name": job.name,
                    "schedule": job.schedule.describe(),
                    "enabled": job.enabled,
                    "paused": state.paused,
                    "next_fire": _iso(state.next_fire),
                    "last_status": state.last_status.value if state.last_status else None,
                    "running": self.running(job.id),
                    "runs": state.run_count,
                    "failures": state.failure_count,
                }
            )
        return rows

