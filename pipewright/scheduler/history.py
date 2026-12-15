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
