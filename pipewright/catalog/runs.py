"""Pipeline run and step-run tracking, queries and retention."""

from __future__ import annotations

import datetime as _dt
import math
import statistics
from typing import Any, Callable, Iterable, Mapping

from ..core.errors import CatalogError, DuplicateError, NotFoundError
from ..core.ids import new_run_id, utcnow
from .database import CatalogDatabase
from .models import RunRecord, RunStatus, StepRunRecord, dumps, to_timestamp

_RUN_COLUMNS = "run_id, pipeline, status, params_json, metrics_json, error, started_at, finished_at"


def _statuses(value: RunStatus | str | Iterable[RunStatus | str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, (str, RunStatus)):
        return [RunStatus.parse(value).value]
    return [RunStatus.parse(v).value for v in value]


def percentile(values: list[float], fraction: float) -> float | None:
    """Linear-interpolated percentile of ``values`` (``fraction`` in [0, 1])."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower, upper = math.floor(position), math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


class RunStore:
    """Records pipeline runs and their steps."""

    def __init__(self, db: CatalogDatabase, *, clock: Callable[[], _dt.datetime] = utcnow) -> None:
        self.db = db
        self.clock = clock

    # -- runs ---------------------------------------------------------------------

    def start_run(
        self,
        pipeline: str,
        *,
        run_id: str | None = None,
        params: Mapping[str, Any] | None = None,
        started_at: _dt.datetime | str | None = None,
    ) -> RunRecord:
        """Insert a new ``running`` run and return it."""
        if not pipeline:
            raise CatalogError("pipeline name must not be empty")
        run_id = run_id or new_run_id()
        if self.find_run(run_id) is not None:
            raise DuplicateError(f"run {run_id!r} already exists", details={"run_id": run_id})
        self.db.execute(
            f"INSERT INTO runs ({_RUN_COLUMNS}) VALUES (?, ?, ?, ?, ?, NULL, ?, NULL)",
            (
                run_id,
                pipeline,
                RunStatus.RUNNING.value,
                dumps(dict(params or {})),
                dumps({}),
                to_timestamp(started_at if started_at is not None else self.clock()),
            ),
        )
        return self.get_run(run_id)
