"""Dataset lineage: which step read which datasets to write which others.

Lineage is stored as one row per (run, step, dataset, role) where role is
``input`` or ``output``.  Edges ``source -> step -> target`` are derived by
pairing the inputs and outputs of the same step in the same run.
:class:`LineageGraph` answers graph questions over those edges: upstream and
downstream traversal with depth limits, impact analysis, paths and DOT
export for Graphviz.
"""

from __future__ import annotations

import collections
import dataclasses
import datetime as _dt
from typing import Any, Callable, Iterable

from ..core.errors import CatalogError, NotFoundError
from ..core.ids import utcnow
from .database import CatalogDatabase
from .models import LineageEdge, to_timestamp

_EDGE_SQL = (
    "SELECT DISTINCT i.dataset AS source, i.step AS step, o.dataset AS target, i.pipeline AS pipeline, "
    "i.run_id AS run_id FROM lineage i JOIN lineage o ON i.run_id IS o.run_id "
    "AND i.pipeline = o.pipeline AND i.step = o.step AND i.role = 'input' AND o.role = 'output'"
)


class LineageStore:
    """Writes lineage rows and builds graphs from them."""

    def __init__(self, db: CatalogDatabase, *, clock: Callable[[], _dt.datetime] = utcnow) -> None:
        self.db = db
        self.clock = clock

    def record(
        self,
        step: str,
        *,
        inputs: Iterable[str] = (),
        outputs: Iterable[str] = (),
        run_id: str | None = None,
        pipeline: str = "",
    ) -> int:
        """Record that ``step`` read ``inputs`` and wrote ``outputs``.

        When ``run_id`` is given and ``pipeline`` is not, the pipeline is
        taken from the run.  Duplicate rows are ignored; the number of new
        rows is returned.
        """
        if not step:
            raise CatalogError("lineage step name must not be empty")
        if run_id is not None and not pipeline:
            row = self.db.query_one("SELECT pipeline FROM runs WHERE run_id = ?", (run_id,))
            if row is None:
                raise NotFoundError("run", run_id)
            pipeline = row["pipeline"]
        now = to_timestamp(self.clock())
        rows = [(run_id, pipeline, step, d, "input", now) for d in dict.fromkeys(inputs)]
        rows += [(run_id, pipeline, step, d, "output", now) for d in dict.fromkeys(outputs)]
        if any(not row[3] for row in rows):
            raise CatalogError(f"lineage of step {step!r} contains an empty dataset name")
        before = int(self.db.scalar("SELECT COUNT(*) FROM lineage", default=0))
        with self.db.transaction():
            self.db.executemany(
                "INSERT OR IGNORE INTO lineage (run_id, pipeline, step, dataset, role, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
        return int(self.db.scalar("SELECT COUNT(*) FROM lineage", default=0)) - before

    def edges(
        self,
        *,
        run_id: str | None = None,
        pipeline: str | None = None,
        dataset: str | None = None,
    ) -> list[LineageEdge]:
        """Derived ``source -> step -> target`` edges, optionally filtered."""
        conditions: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            conditions.append("i.run_id = ?")
            params.append(run_id)
        if pipeline is not None:
            conditions.append("i.pipeline = ?")
            params.append(pipeline)
        if dataset is not None:
            conditions.append("(i.dataset = ? OR o.dataset = ?)")
            params.extend([dataset, dataset])
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        rows = self.db.query(f"{_EDGE_SQL}{where} ORDER BY i.pipeline, i.step, i.dataset, o.dataset", params)
        return [
            LineageEdge(row["source"], row["step"], row["target"], row["pipeline"], row["run_id"]) for row in rows
        ]

    def datasets_of_run(self, run_id: str) -> dict[str, list[str]]:
        """Datasets a run read (``inputs``) and wrote (``outputs``)."""
        rows = self.db.query("SELECT DISTINCT dataset, role FROM lineage WHERE run_id = ? ORDER BY dataset", (run_id,))
        result: dict[str, list[str]] = {"inputs": [], "outputs": []}
        for row in rows:
            result["inputs" if row["role"] == "input" else "outputs"].append(row["dataset"])
        return result

    def runs_of_dataset(self, dataset: str, *, role: str | None = None) -> list[str]:
        """Run ids that read and/or wrote ``dataset``, newest first."""
        if role not in (None, "input", "output"):
            raise CatalogError(f"role must be 'input' or 'output', got {role!r}")
        sql = (
            "SELECT DISTINCT l.run_id FROM lineage l JOIN runs r ON r.run_id = l.run_id WHERE l.dataset = ?"
            + (" AND l.role = ?" if role else "")
            + " ORDER BY r.started_at DESC"
        )
        params: tuple[Any, ...] = (dataset, role) if role else (dataset,)
        return [row["run_id"] for row in self.db.query(sql, params)]

    def graph(self, *, run_id: str | None = None, pipeline: str | None = None) -> "LineageGraph":
        return LineageGraph(self.edges(run_id=run_id, pipeline=pipeline))


@dataclasses.dataclass(frozen=True)
class ImpactReport:
    """Everything downstream of a dataset."""

    dataset: str
    datasets: dict[str, int]
    steps: list[str]
    pipelines: list[str]

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def step_key(pipeline: str, step: str) -> str:
    return f"{pipeline}:{step}" if pipeline else step


class LineageGraph:
    """In-memory bipartite graph of datasets and steps."""

    def __init__(self, edges: Iterable[LineageEdge]) -> None:
        unique = {dataclasses.replace(edge, run_id=None) for edge in edges}
        self.edges = sorted(unique, key=lambda e: (e.pipeline, e.step, e.source, e.target))
        self._consumers: dict[str, set[str]] = collections.defaultdict(set)
        self._producers: dict[str, set[str]] = collections.defaultdict(set)
        self._step_inputs: dict[str, set[str]] = collections.defaultdict(set)
        self._step_outputs: dict[str, set[str]] = collections.defaultdict(set)
        self._step_pipeline: dict[str, str] = {}
        for edge in self.edges:
            key = step_key(edge.pipeline, edge.step)
            self._consumers[edge.source].add(key)
            self._producers[edge.target].add(key)
            self._step_inputs[key].add(edge.source)
            self._step_outputs[key].add(edge.target)
            self._step_pipeline[key] = edge.pipeline

    def datasets(self) -> list[str]:
        return sorted(set(self._consumers) | set(self._producers))

    def steps(self) -> list[str]:
        return sorted(self._step_pipeline)
