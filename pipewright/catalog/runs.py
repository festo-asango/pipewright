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

    def finish_run(
        self,
        run_id: str,
        status: RunStatus | str = RunStatus.SUCCESS,
        *,
        error: str | None = None,
        metrics: Mapping[str, Any] | None = None,
        finished_at: _dt.datetime | str | None = None,
    ) -> RunRecord:
        """Mark a run finished; metrics are merged into existing ones."""
        final = RunStatus.parse(status)
        if not final.is_terminal:
            raise CatalogError(f"cannot finish run {run_id!r} with non-final status {final.value!r}")
        current = self.get_run(run_id)
        if current.status.is_terminal:
            raise CatalogError(
                f"run {run_id!r} already finished with status {current.status.value!r}", details={"run_id": run_id}
            )
        merged = {**current.metrics, **dict(metrics or {})}
        end = to_timestamp(finished_at if finished_at is not None else self.clock())
        self.db.execute(
            "UPDATE runs SET status = ?, error = ?, metrics_json = ?, finished_at = ? WHERE run_id = ?",
            (final.value, error, dumps(merged), end, run_id),
        )
        return self.get_run(run_id)

    def save_run(self, record: RunRecord) -> RunRecord:
        """Insert or fully replace a run record (used by imports)."""
        self.db.execute(
            f"INSERT INTO runs ({_RUN_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(run_id) DO UPDATE SET pipeline = excluded.pipeline, status = excluded.status, "
            "params_json = excluded.params_json, metrics_json = excluded.metrics_json, error = excluded.error, "
            "started_at = excluded.started_at, finished_at = excluded.finished_at",
            (
                record.run_id,
                record.pipeline,
                record.status.value,
                dumps(record.params),
                dumps(record.metrics),
                record.error,
                to_timestamp(record.started_at),
                to_timestamp(record.finished_at),
            ),
        )
        return self.get_run(record.run_id)

    def find_run(self, run_id: str) -> RunRecord | None:
        row = self.db.query_one(f"SELECT {_RUN_COLUMNS} FROM runs WHERE run_id = ?", (run_id,))
        return RunRecord.from_row(row) if row is not None else None

    def get_run(self, run_id: str) -> RunRecord:
        record = self.find_run(run_id)
        if record is None:
            recent = [r["run_id"] for r in self.db.query("SELECT run_id FROM runs ORDER BY started_at DESC LIMIT 50")]
            raise NotFoundError("run", run_id, recent)
        return record

    def delete_run(self, run_id: str) -> None:
        """Delete a run together with its steps and lineage."""
        cursor = self.db.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
        if cursor.rowcount == 0:
            raise NotFoundError("run", run_id)

    @staticmethod
    def _run_filters(
        *,
        pipeline: str | None = None,
        status: RunStatus | str | Iterable[RunStatus | str] | None = None,
        since: _dt.datetime | str | None = None,
        until: _dt.datetime | str | None = None,
    ) -> tuple[str, list[Any]]:
        conditions: list[str] = []
        params: list[Any] = []
        if pipeline is not None:
            conditions.append("pipeline = ?")
            params.append(pipeline)
        statuses = _statuses(status)
        if statuses:
            conditions.append(f"status IN ({', '.join('?' for _ in statuses)})")
            params.extend(statuses)
        if since is not None:
            conditions.append("started_at >= ?")
            params.append(to_timestamp(since))
        if until is not None:
            conditions.append("started_at < ?")
            params.append(to_timestamp(until))
        return (" WHERE " + " AND ".join(conditions) if conditions else ""), params

    def list_runs(
        self,
        *,
        pipeline: str | None = None,
        status: RunStatus | str | Iterable[RunStatus | str] | None = None,
        since: _dt.datetime | str | None = None,
        until: _dt.datetime | str | None = None,
        limit: int | None = None,
        offset: int = 0,
        newest_first: bool = True,
    ) -> list[RunRecord]:
        """Runs filtered by pipeline, status and a ``[since, until)`` start window."""
        where, params = self._run_filters(pipeline=pipeline, status=status, since=since, until=until)
        direction = "DESC" if newest_first else "ASC"
        sql = f"SELECT {_RUN_COLUMNS} FROM runs{where} ORDER BY started_at {direction}, run_id {direction}"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        return [RunRecord.from_row(row) for row in self.db.query(sql, params)]

    def count_runs(self, **filters: Any) -> int:
        where, params = self._run_filters(**filters)
        return int(self.db.scalar(f"SELECT COUNT(*) FROM runs{where}", params, default=0))

    def latest_run(self, pipeline: str, *, status: RunStatus | str | None = None) -> RunRecord | None:
        runs = self.list_runs(pipeline=pipeline, status=status, limit=1)
        return runs[0] if runs else None

    def pipelines(self) -> list[dict[str, Any]]:
        """Every pipeline with its run count and most recent start."""
        rows = self.db.query(
            "SELECT pipeline, COUNT(*) AS runs, MAX(started_at) AS last_started, "
            "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failures "
            "FROM runs GROUP BY pipeline ORDER BY pipeline"
        )
        return [dict(row) for row in rows]

    # -- steps ---------------------------------------------------------------------

    def start_step(
        self,
        run_id: str,
        step: str,
        *,
        started_at: _dt.datetime | str | None = None,
    ) -> StepRunRecord:
        """Record that a step started; restarting a step counts an attempt."""
        self.get_run(run_id)
        when = to_timestamp(started_at if started_at is not None else self.clock())
        self.db.execute(
            "INSERT INTO step_runs (run_id, step, status, started_at, attempts) VALUES (?, ?, ?, ?, 1) "
            "ON CONFLICT(run_id, step) DO UPDATE SET status = excluded.status, started_at = excluded.started_at, "
            "finished_at = NULL, error = NULL, attempts = step_runs.attempts + 1",
            (run_id, step, RunStatus.RUNNING.value, when),
        )
        return self.get_step(run_id, step)

    def finish_step(
        self,
        run_id: str,
        step: str,
        status: RunStatus | str = RunStatus.SUCCESS,
        *,
        error: str | None = None,
        metrics: Mapping[str, Any] | None = None,
        rows_in: int | None = None,
        rows_out: int | None = None,
        finished_at: _dt.datetime | str | None = None,
    ) -> StepRunRecord:
        """Close a step; an unknown step is created on the fly."""
        final = RunStatus.parse(status)
        if self.find_step(run_id, step) is None:
            self.start_step(run_id, step, started_at=finished_at)
        current = self.get_step(run_id, step)
        self.db.execute(
            "UPDATE step_runs SET status = ?, error = ?, metrics_json = ?, rows_in = COALESCE(?, rows_in), "
            "rows_out = COALESCE(?, rows_out), finished_at = ? WHERE run_id = ? AND step = ?",
            (
                final.value,
                error,
                dumps({**current.metrics, **dict(metrics or {})}),
                rows_in,
                rows_out,
                to_timestamp(finished_at if finished_at is not None else self.clock()),
                run_id,
                step,
            ),
        )
        return self.get_step(run_id, step)

    def save_step(self, record: StepRunRecord) -> None:
        """Insert or replace a step record verbatim (used by imports)."""
        self.db.execute(
            "INSERT OR REPLACE INTO step_runs (run_id, step, status, started_at, finished_at, error, metrics_json,"
            " rows_in, rows_out, attempts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record.run_id,
                record.step,
                record.status.value,
                to_timestamp(record.started_at),
                to_timestamp(record.finished_at),
                record.error,
                dumps(record.metrics),
                record.rows_in,
                record.rows_out,
                record.attempts,
            ),
        )

    def find_step(self, run_id: str, step: str) -> StepRunRecord | None:
        row = self.db.query_one("SELECT * FROM step_runs WHERE run_id = ? AND step = ?", (run_id, step))
        return StepRunRecord.from_row(row) if row is not None else None

    def get_step(self, run_id: str, step: str) -> StepRunRecord:
        record = self.find_step(run_id, step)
        if record is None:
            raise NotFoundError(f"step of run {run_id!r}", step, [s.step for s in self.steps(run_id)])
        return record
