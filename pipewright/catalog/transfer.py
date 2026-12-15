"""Export the whole catalog to JSON and import it back.

The document is self-describing (``format``/``version`` header) and
contains datasets (with tags), dataset versions, runs, step runs and raw
lineage rows.  Imports run in a single transaction: either everything is
applied or nothing is.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import os
from pathlib import Path
from typing import Any, Mapping

from ..core.errors import CatalogError, PipewrightError
from ..core.ids import utcnow
from ..core.schema import Schema
from .database import CatalogDatabase
from .datasets import DatasetStore, normalize_tag
from .models import RunRecord, RunStatus, StepRunRecord, dumps, from_timestamp, to_timestamp
from .runs import RunStore

EXPORT_FORMAT = "pipewright-catalog"
EXPORT_VERSION = 1
_TABLES_IN_DELETE_ORDER = ("lineage", "step_runs", "runs", "dataset_versions", "dataset_tags", "datasets")


@dataclasses.dataclass
class ImportSummary:
    """Counts of records written by :func:`import_catalog`."""

    datasets: int = 0
    versions: int = 0
    runs: int = 0
    steps: int = 0
    lineage: int = 0

    def to_dict(self) -> dict[str, int]:
        return dataclasses.asdict(self)


def export_catalog(
    db: CatalogDatabase,
    *,
    include_runs: bool = True,
    since: _dt.datetime | str | None = None,
) -> dict[str, Any]:
    """Return the catalog content as a JSON-serialisable dictionary.

    ``since`` limits runs (and their steps and lineage) to those started at
    or after the given instant; datasets and versions are always complete.
    """
    datasets = DatasetStore(db)
    runs = RunStore(db)
    document: dict[str, Any] = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "schema_version": db.schema_version,
        "exported_at": to_timestamp(utcnow()),
        "datasets": [record.to_dict() for record in datasets.list()],
        "versions": [
            version.to_dict()
            for name in datasets.names()
            for version in reversed(datasets.versions(name))
        ],
        "runs": [],
        "steps": [],
        "lineage": [],
    }
    if include_runs:
        selected = runs.list_runs(since=since, newest_first=False)
        run_ids = {run.run_id for run in selected}
        for run in selected:
            data = run.to_dict()
            data.pop("duration")
            document["runs"].append(data)
            for step in runs.steps(run.run_id):
                step_data = step.to_dict()
                step_data.pop("duration")
                document["steps"].append(step_data)
        for row in db.query("SELECT run_id, pipeline, step, dataset, role, created_at FROM lineage ORDER BY id"):
            if row["run_id"] is None or row["run_id"] in run_ids:
                document["lineage"].append(dict(row))
    return document
