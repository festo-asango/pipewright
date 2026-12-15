"""Job definitions and their persistent runtime state."""

from __future__ import annotations

import dataclasses
import datetime as _dt
import enum
import re
from typing import Any, Mapping

from ..core.errors import SchedulerError
from ..core.ids import new_id, stable_hash
from .schedules import Schedule, coerce_schedule
from .tzutil import parse_moment, to_utc

_TARGET_RE = re.compile(r"^[A-Za-z_][\w.\-]*(?::[A-Za-z_][\w.]*)?$")
_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


class CatchUpPolicy(str, enum.Enum):
    """What to do with fire times that passed while the scheduler was not looking.

    * ``skip`` - drop them (each is reported as ``job.missed``)
    * ``run_once`` - run a single catch-up for all of them
    * ``run_all`` - run once per missed fire time, oldest first
    """

    SKIP = "skip"
    RUN_ONCE = "run_once"
    RUN_ALL = "run_all"

    @classmethod
    def parse(cls, value: "CatchUpPolicy | str") -> "CatchUpPolicy":
        if isinstance(value, cls):
            return value
        key = str(value).strip().lower().replace("-", "_")
        for member in cls:
            if member.value == key:
                return member
        raise SchedulerError(
            f"unknown catch-up policy {value!r}; expected skip, run_once or run_all", details={"value": value}
        )


class RunStatus(str, enum.Enum):
    """Outcome of one job execution."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    MISSED = "missed"

    @property
    def is_failure(self) -> bool:
        return self in (RunStatus.FAILED, RunStatus.TIMEOUT)


def _optional_seconds(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, _dt.timedelta):
        value = value.total_seconds()
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise SchedulerError(f"job {field} must be a number of seconds, got {value!r}") from None
    if seconds < 0:
        raise SchedulerError(f"job {field} must not be negative, got {seconds}")
    return seconds


@dataclasses.dataclass
class Job:
    """A schedulable unit of work.

    ``target`` is a reference resolved at run time: a name registered in
    :data:`pipewright.scheduler.runner.TARGETS` or an import path such as
    ``"mypkg.tasks:refresh"``.  ``params`` are passed to it as keyword
    arguments.
    """

    id: str
    target: str
    schedule: Schedule
    name: str = ""
    params: dict[str, Any] = dataclasses.field(default_factory=dict)
    enabled: bool = True
    timezone: str | None = None
    max_concurrent: int = 1
    catch_up: CatchUpPolicy = CatchUpPolicy.SKIP
    misfire_grace: float | None = None
    timeout: float | None = None
    jitter: float = 0.0
    tags: tuple[str, ...] = ()
    description: str = ""
    created_at: _dt.datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _ID_RE.match(self.id):
            raise SchedulerError(
                f"invalid job id {self.id!r}; use letters, digits, '_', '-' or '.'", details={"job": self.id}
            )
        if not isinstance(self.target, str) or not _TARGET_RE.match(self.target.strip()):
            raise SchedulerError(
                f"invalid target {self.target!r} for job {self.id!r}; expected a registered name or 'module:function'",
                details={"job": self.id},
            )
        self.target = self.target.strip()
        self.schedule = coerce_schedule(self.schedule, timezone=self.timezone)
        self.name = self.name or self.id
        self.params = dict(self.params or {})
        self.catch_up = CatchUpPolicy.parse(self.catch_up)
        if not isinstance(self.max_concurrent, int) or self.max_concurrent < 1:
            raise SchedulerError(f"job {self.id!r}: max_concurrent must be a positive integer, got {self.max_concurrent!r}")
        self.misfire_grace = _optional_seconds(self.misfire_grace, "misfire_grace")
        self.timeout = _optional_seconds(self.timeout, "timeout")
        if self.timeout == 0:
            raise SchedulerError(f"job {self.id!r}: timeout must be positive when given")
        self.jitter = _optional_seconds(self.jitter, "jitter") or 0.0
        self.tags = tuple(sorted({str(t) for t in self.tags}))
        if isinstance(self.created_at, str):
            self.created_at = parse_moment(self.created_at)
        elif self.created_at is not None:
            self.created_at = to_utc(self.created_at)

    @classmethod
    def create(
        cls,
        target: str,
        schedule: Schedule | str | Mapping[str, Any],
        *,
        id: str | None = None,
        **options: Any,
    ) -> "Job":
        """Build a job, generating an id when none is given."""
        return cls(id=id or new_id("job_"), target=target, schedule=schedule, **options)  # type: ignore[arg-type]

    def jitter_for(self, fire_time: _dt.datetime) -> _dt.timedelta:
        """Deterministic delay in ``[0, jitter)`` for one fire time.

        Derived from a hash of the job id and the fire time, so restarts and
        replicas agree on the delay and tests are reproducible.
        """
        if not self.jitter:
            return _dt.timedelta(0)
        digest = stable_hash([self.id, to_utc(fire_time).isoformat()], length=8)
        fraction = int(digest, 16) / 16**8
        return _dt.timedelta(seconds=round(self.jitter * fraction, 3))

    def replace(self, **changes: Any) -> "Job":
        """Copy with ``changes`` applied and validated."""
        return dataclasses.replace(self, **changes)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "target": self.target,
            "schedule": self.schedule.to_dict(),
            "params": dict(self.params),
            "enabled": self.enabled,
            "max_concurrent": self.max_concurrent,
            "catch_up": self.catch_up.value,
            "jitter": self.jitter,
        }
        for key in ("timezone", "misfire_grace", "timeout"):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        if self.tags:
            data["tags"] = list(self.tags)
        if self.description:
            data["description"] = self.description
        if self.created_at is not None:
            data["created_at"] = self.created_at.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Job":
        known = {f.name for f in dataclasses.fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise SchedulerError(f"unknown job option(s): {', '.join(unknown)}", details={"job": data.get("id")})
        for required in ("id", "target", "schedule"):
            if required not in data:
                raise SchedulerError(f"job definition is missing {required!r}", details={"job": data.get("id")})
        values = dict(data)
        values["tags"] = tuple(values.get("tags", ()))
        return cls(**values)


@dataclasses.dataclass
class JobState:
    """Bookkeeping the scheduler keeps per job between ticks and restarts."""

    next_fire: _dt.datetime | None = None
    last_fire: _dt.datetime | None = None
    last_started: _dt.datetime | None = None
    last_finished: _dt.datetime | None = None
    last_status: RunStatus | None = None
    last_error: str | None = None
    paused: bool = False
    run_count: int = 0
    failure_count: int = 0
    consecutive_failures: int = 0
    missed_count: int = 0

    _TIMES = ("next_fire", "last_fire", "last_started", "last_finished")

    def record_result(self, status: RunStatus, finished: _dt.datetime | None, error: str | None) -> None:
        """Fold a finished execution into the counters."""
        self.last_status = status
        self.last_finished = finished
        self.last_error = error
        if status in (RunStatus.SKIPPED, RunStatus.MISSED):
            self.missed_count += 1
            return
        self.run_count += 1
        if status.is_failure:
            self.failure_count += 1
            self.consecutive_failures += 1
        elif status is RunStatus.SUCCESS:
            self.consecutive_failures = 0

    def to_dict(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        for key in self._TIMES:
            value = data[key]
            data[key] = value.isoformat() if value is not None else None
        data["last_status"] = self.last_status.value if self.last_status is not None else None
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "JobState":
        values = {k: v for k, v in data.items() if k in {f.name for f in dataclasses.fields(cls)}}
        for key in cls._TIMES:
            if values.get(key):
                values[key] = parse_moment(values[key])
        if values.get("last_status"):
            values["last_status"] = RunStatus(values["last_status"])
        return cls(**values)
