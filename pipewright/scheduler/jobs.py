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
