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


def _check_header(data: Mapping[str, Any]) -> None:
    if data.get("format") != EXPORT_FORMAT:
        raise CatalogError(f"not a pipewright catalog export (format {data.get('format')!r})")
    version = data.get("version")
    if not isinstance(version, int) or version > EXPORT_VERSION:
        raise CatalogError(
            f"unsupported catalog export version {version!r}; this release reads up to {EXPORT_VERSION}",
            details={"version": version},
        )


def import_catalog(db: CatalogDatabase, data: Mapping[str, Any], *, mode: str = "merge") -> ImportSummary:
    """Load an export produced by :func:`export_catalog`.

    ``mode="merge"`` upserts records by their natural keys (dataset name,
    dataset/version, run id, run/step); ``mode="replace"`` empties the
    catalog first.
    """
    if mode not in ("merge", "replace"):
        raise CatalogError(f"unknown import mode {mode!r}; expected 'merge' or 'replace'")
    _check_header(data)
    summary = ImportSummary()
    runs = RunStore(db)
    with db.transaction():
        if mode == "replace":
            for table in _TABLES_IN_DELETE_ORDER:
                db.execute(f"DELETE FROM {table}")
        for index, entry in enumerate(data.get("datasets", [])):
            _guard("dataset", index, lambda: _import_dataset(db, entry))
            summary.datasets += 1
        for index, entry in enumerate(data.get("versions", [])):
            summary.versions += _guard("version", index, lambda: _import_version(db, entry))
        for index, entry in enumerate(data.get("runs", [])):
            _guard("run", index, lambda: runs.save_run(_run_record(entry)))
            summary.runs += 1
        for index, entry in enumerate(data.get("steps", [])):
            _guard("step", index, lambda: runs.save_step(_step_record(entry)))
            summary.steps += 1
        for index, entry in enumerate(data.get("lineage", [])):
            summary.lineage += _guard("lineage row", index, lambda: _import_lineage(db, entry))
    return summary


def _guard(kind: str, index: int, action: Any) -> Any:
    try:
        return action()
    except (KeyError, TypeError, ValueError) as exc:
        raise CatalogError(f"invalid {kind} #{index} in catalog import: {exc!r}", details={"index": index}) from exc
    except PipewrightError as exc:
        raise CatalogError(f"cannot import {kind} #{index}: {exc.message}", details={"index": index}) from exc


def _import_dataset(db: CatalogDatabase, entry: Mapping[str, Any]) -> None:
    schema = entry.get("schema")
    if schema is not None:
        Schema.from_dict(schema)  # validate before writing
    created = to_timestamp(entry.get("created_at") or utcnow())
    updated = to_timestamp(entry.get("updated_at") or created)
    db.execute(
        "INSERT INTO datasets (name, location, format, schema_json, owner, description, properties_json, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET location = excluded.location,"
        " format = excluded.format, schema_json = excluded.schema_json, owner = excluded.owner,"
        " description = excluded.description, properties_json = excluded.properties_json,"
        " updated_at = excluded.updated_at",
        (
            entry["name"],
            entry.get("location", ""),
            entry.get("format", ""),
            dumps(schema),
            entry.get("owner", ""),
            entry.get("description", ""),
            dumps(entry.get("properties") or {}),
            created,
            updated,
        ),
    )
    dataset_id = db.scalar("SELECT id FROM datasets WHERE name = ?", (entry["name"],))
    db.execute("DELETE FROM dataset_tags WHERE dataset_id = ?", (dataset_id,))
    db.executemany(
        "INSERT OR IGNORE INTO dataset_tags (dataset_id, tag) VALUES (?, ?)",
        [(dataset_id, normalize_tag(tag)) for tag in entry.get("tags", [])],
    )


def _import_version(db: CatalogDatabase, entry: Mapping[str, Any]) -> int:
    dataset_id = db.scalar("SELECT id FROM datasets WHERE name = ?", (entry["dataset"],))
    if dataset_id is None:
        raise CatalogError(f"version refers to unknown dataset {entry['dataset']!r}")
    cursor = db.execute(
        "INSERT OR IGNORE INTO dataset_versions (dataset_id, version, row_count, content_hash, column_stats_json,"
        " schema_json, run_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            dataset_id,
            int(entry["version"]),
            entry.get("row_count"),
            entry.get("content_hash"),
            dumps(entry.get("column_stats") or {}),
            dumps(entry.get("schema")),
            entry.get("run_id"),
            to_timestamp(entry.get("created_at") or utcnow()),
        ),
    )
    return cursor.rowcount


def _run_record(entry: Mapping[str, Any]) -> RunRecord:
    return RunRecord(
        run_id=entry["run_id"],
        pipeline=entry["pipeline"],
        status=RunStatus.parse(entry.get("status", "success")),
        params=dict(entry.get("params") or {}),
        metrics=dict(entry.get("metrics") or {}),
        error=entry.get("error"),
        started_at=from_timestamp(entry.get("started_at")),
        finished_at=from_timestamp(entry.get("finished_at")),
    )


def _step_record(entry: Mapping[str, Any]) -> StepRunRecord:
    return StepRunRecord(
        run_id=entry["run_id"],
        step=entry["step"],
        status=RunStatus.parse(entry.get("status", "success")),
        started_at=from_timestamp(entry.get("started_at")),
        finished_at=from_timestamp(entry.get("finished_at")),
        error=entry.get("error"),
        metrics=dict(entry.get("metrics") or {}),
        rows_in=entry.get("rows_in"),
        rows_out=entry.get("rows_out"),
        attempts=int(entry.get("attempts", 1)),
    )


def _import_lineage(db: CatalogDatabase, entry: Mapping[str, Any]) -> int:
    if entry["role"] not in ("input", "output"):
        raise CatalogError(f"lineage role must be 'input' or 'output', got {entry['role']!r}")
    cursor = db.execute(
        "INSERT OR IGNORE INTO lineage (run_id, pipeline, step, dataset, role, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            entry.get("run_id"),
            entry.get("pipeline", ""),
            entry["step"],
            entry["dataset"],
            entry["role"],
            to_timestamp(entry.get("created_at") or utcnow()),
        ),
    )
    return cursor.rowcount


def write_export(db: CatalogDatabase, path: str | os.PathLike[str], **options: Any) -> Path:
    """Export to a JSON file (written atomically); returns the path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    try:
        temporary.write_text(json.dumps(export_catalog(db, **options), indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, target)
    except OSError as exc:
        raise CatalogError(f"cannot write catalog export {target}: {exc}", details={"path": str(target)}) from exc
    return target


def read_import(db: CatalogDatabase, path: str | os.PathLike[str], *, mode: str = "merge") -> ImportSummary:
    """Import a JSON file written by :func:`write_export`."""
    source = Path(path)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CatalogError(f"cannot read catalog export {source}: {exc}", details={"path": str(source)}) from exc
    except json.JSONDecodeError as exc:
        raise CatalogError(
            f"catalog export {source} is not valid JSON: {exc.msg} (line {exc.lineno})", details={"path": str(source)}
        ) from exc
    if not isinstance(data, dict):
        raise CatalogError(f"catalog export {source} must contain a JSON object")
    return import_catalog(db, data, mode=mode)
