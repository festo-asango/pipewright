"""Execution records and a bounded in-memory history of them."""

from __future__ import annotations

import collections
import dataclasses
import datetime as _dt
import statistics
import threading
from typing import Any, Iterable

from ..core.errors import SchedulerError
from ..core.ids import new_id
from .jobs import RunStatus


@dataclasses.dataclass
class ExecutionRecord:
    """One attempt to run a job for one fire time.

    ``trigger`` says why it ran: ``schedule`` (on time), ``catch_up`` (a
    missed fire time replayed by the catch-up policy) or ``manual``.
    """

    job_id: str
    scheduled_for: _dt.datetime | None
    status: RunStatus = RunStatus.PENDING
    run_id: str = dataclasses.field(default_factory=lambda: new_id("exec_"))
    trigger: str = "schedule"
    started_at: _dt.datetime | None = None
    finished_at: _dt.datetime | None = None
    error: str | None = None
    result: Any = None
    details: dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def duration(self) -> float | None:
        """Seconds between start and finish, when both are known."""
        if self.started_at is None or self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds()

    @property
    def delay(self) -> float | None:
        """Seconds the start lagged behind the scheduled fire time."""
        if self.started_at is None or self.scheduled_for is None:
            return None
        return (self.started_at - self.scheduled_for).total_seconds()

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "run_id": self.run_id,
            "job_id": self.job_id,
            "status": self.status.value,
            "trigger": self.trigger,
            "scheduled_for": _iso(self.scheduled_for),
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
            "duration": self.duration,
        }
        if self.error is not None:
            data["error"] = self.error
        if self.result is not None:
            data["result"] = self.result if isinstance(self.result, (str, int, float, bool)) else repr(self.result)
        if self.details:
            data["details"] = dict(self.details)
        return data


def _iso(value: _dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


@dataclasses.dataclass(frozen=True)
class HistoryStats:
    """Summary of a job's recent executions."""

    total: int
    by_status: dict[str, int]
    success_rate: float | None
    mean_duration: float | None
    max_duration: float | None
    median_delay: float | None
    last_success: _dt.datetime | None
    last_failure: _dt.datetime | None

    def to_dict(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        data["last_success"] = _iso(self.last_success)
        data["last_failure"] = _iso(self.last_failure)
        return data


class ExecutionHistory:
    """Keeps the most recent ``max_per_job`` records of every job.

    Records are stored by reference, so a record added when a run starts is
    updated in place when the run finishes.
    """

    def __init__(self, max_per_job: int = 100) -> None:
        if max_per_job < 1:
            raise SchedulerError(f"max_per_job must be at least 1, got {max_per_job}")
        self.max_per_job = max_per_job
        self._records: dict[str, collections.deque[ExecutionRecord]] = {}
        self._lock = threading.Lock()

    def add(self, record: ExecutionRecord) -> ExecutionRecord:
        with self._lock:
            queue = self._records.setdefault(record.job_id, collections.deque(maxlen=self.max_per_job))
            queue.append(record)
        return record

    def for_job(
        self,
        job_id: str,
        *,
        limit: int | None = None,
        status: RunStatus | Iterable[RunStatus] | None = None,
    ) -> list[ExecutionRecord]:
        """Records of one job, newest first, optionally filtered by status."""
        with self._lock:
            records = list(reversed(self._records.get(job_id, ())))
        if status is not None:
            wanted = {status} if isinstance(status, RunStatus) else set(status)
            records = [r for r in records if r.status in wanted]
        return records[:limit] if limit is not None else records

    def latest(self, job_id: str) -> ExecutionRecord | None:
        with self._lock:
            queue = self._records.get(job_id)
            return queue[-1] if queue else None

    def recent(self, limit: int = 20) -> list[ExecutionRecord]:
        """Newest records across all jobs (by start, then scheduled time)."""
        with self._lock:
            records = [record for queue in self._records.values() for record in queue]
        floor = _dt.datetime.min.replace(tzinfo=_dt.timezone.utc)
        records.sort(key=lambda r: (r.started_at or r.scheduled_for or floor), reverse=True)
        return records[:limit]

    def stats(self, job_id: str) -> HistoryStats:
        records = self.for_job(job_id)
        counts = collections.Counter(r.status.value for r in records)
        finished = [r for r in records if r.status in (RunStatus.SUCCESS, RunStatus.FAILED, RunStatus.TIMEOUT)]
        successes = [r for r in finished if r.status is RunStatus.SUCCESS]
        failures = [r for r in finished if r.status.is_failure]
        durations = [d for d in (r.duration for r in finished) if d is not None]
        delays = [d for d in (r.delay for r in records) if d is not None]
        return HistoryStats(
            total=len(records),
            by_status=dict(sorted(counts.items())),
            success_rate=len(successes) / len(finished) if finished else None,
            mean_duration=statistics.fmean(durations) if durations else None,
            max_duration=max(durations) if durations else None,
            median_delay=statistics.median(delays) if delays else None,
            last_success=successes[0].finished_at if successes else None,
            last_failure=failures[0].finished_at if failures else None,
        )

    def clear(self, job_id: str | None = None) -> None:
        with self._lock:
            if job_id is None:
                self._records.clear()
            else:
                self._records.pop(job_id, None)

    def __len__(self) -> int:
        with self._lock:
            return sum(len(queue) for queue in self._records.values())
