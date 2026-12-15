"""Run checkpoints: persisted step outputs that let a failed run resume.

Layout of a run directory::

    <run_dir>/<run_id>/manifest.json            run metadata and completed steps
    <run_dir>/<run_id>/steps/<step>/data.jsonl  output rows
    <run_dir>/<run_id>/steps/<step>/schema.json
    <run_dir>/<run_id>/steps/<step>/result.json the step's StepResult

Resuming a run re-opens its directory, checks that the pipeline definition
has not changed (by fingerprint) and restores the outputs of every completed
step instead of executing it again.
"""

from __future__ import annotations

import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..core.errors import PipelineError
from ..core.table import Table
from .results import StepResult, StepStatus, to_jsonable
from .serialize import read_json, read_table, write_json, write_table

MANIFEST_FILE = "manifest.json"
RESULT_FILE = "result.json"
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class RunCheckpoint:
    """Checkpoint state of a single run (thread-safe)."""

    def __init__(self, directory: Path, manifest: dict[str, Any]) -> None:
        self.directory = directory
        self._manifest = manifest
        self._lock = threading.Lock()

    @property
    def run_id(self) -> str:
        return self._manifest["run_id"]

    @property
    def pipeline(self) -> str:
        return self._manifest.get("pipeline", "")

    @property
    def fingerprint(self) -> str | None:
        return self._manifest.get("fingerprint")

    @property
    def status(self) -> str:
        return self._manifest.get("status", "running")

    @property
    def params(self) -> dict[str, Any]:
        return dict(self._manifest.get("params", {}))

    @property
    def manifest(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._manifest)

    def _step_dir(self, step_id: str) -> Path:
        return self.directory / "steps" / step_id

    def _save_manifest(self) -> None:
        self._manifest["updated_at"] = time.time()
        write_json(self.directory / MANIFEST_FILE, self._manifest)

    def verify(self, fingerprint: str, *, force: bool = False) -> None:
        """Refuse to resume with a pipeline whose definition changed."""
        if self.fingerprint and fingerprint != self.fingerprint and not force:
            raise PipelineError(
                f"pipeline {self.pipeline!r} changed since run {self.run_id} started; "
                "start a new run or resume with force=True",
                details={"run_id": self.run_id, "expected": self.fingerprint, "actual": fingerprint},
            )

    def save_step(self, result: StepResult, table: Table | None) -> None:
        """Persist the output and result of a successfully completed step."""
        if result.status is not StepStatus.SUCCEEDED:
            return
        step_dir = self._step_dir(result.step_id)
        if table is not None:
            write_table(table, step_dir)
        write_json(step_dir / RESULT_FILE, result.to_dict())
        with self._lock:
            self._manifest.setdefault("completed", {})[result.step_id] = {
                "rows": None if table is None else table.num_rows,
                "has_output": table is not None,
                "finished_at": result.finished_at,
            }
            self._save_manifest()

    def has_step(self, step_id: str) -> bool:
        with self._lock:
            return step_id in self._manifest.get("completed", {})

    def completed_steps(self) -> list[str]:
        with self._lock:
            return list(self._manifest.get("completed", {}))

    def load_output(self, step_id: str) -> Table | None:
        """Restored output table of a completed step (``None`` if it had none)."""
        with self._lock:
            info = self._manifest.get("completed", {}).get(step_id)
        if info is None:
            raise PipelineError(f"step {step_id!r} has no checkpoint in run {self.run_id}", details={"step": step_id})
        if not info.get("has_output"):
            return None
        return read_table(self._step_dir(step_id))

    def load_result(self, step_id: str) -> StepResult:
        return StepResult.from_dict(read_json(self._step_dir(step_id) / RESULT_FILE))

    def forget(self, *step_ids: str) -> None:
        """Mark steps as not completed so a resume runs them again."""
        with self._lock:
            completed = self._manifest.get("completed", {})
            for step_id in step_ids:
                completed.pop(step_id, None)
                shutil.rmtree(self._step_dir(step_id), ignore_errors=True)
            self._save_manifest()

    def mark_running(self) -> None:
        with self._lock:
            self._manifest["status"] = "running"
            self._manifest["attempt"] = int(self._manifest.get("attempt", 0)) + 1
            self._save_manifest()

    def finish(self, status: str, *, error: str | None = None, results: Iterable[StepResult] = ()) -> None:
        """Record the final status; ``results`` keeps every step outcome for run history."""
        with self._lock:
            self._manifest["status"] = status
            self._manifest["finished_at"] = time.time()
            summaries = [r.to_dict() for r in results]
            if summaries:
                self._manifest.setdefault("history", []).append(
                    {"attempt": self._manifest.get("attempt", 1), "status": status, "steps": summaries}
                )
            if error:
                self._manifest["error"] = error
            else:
                self._manifest.pop("error", None)
            self._save_manifest()

    def __repr__(self) -> str:
        return f"<RunCheckpoint {self.run_id} {self.status}: {len(self.completed_steps())} steps done>"


class RunStore:
    """Directory holding the checkpoints of many runs."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory).expanduser()

    def run_path(self, run_id: str) -> Path:
        if not _RUN_ID_RE.match(run_id):
            raise PipelineError(f"invalid run id {run_id!r}", details={"run_id": run_id})
        return self.directory / run_id

    def exists(self, run_id: str) -> bool:
        return (self.run_path(run_id) / MANIFEST_FILE).exists()

    def create(self, run_id: str, *, pipeline: str, fingerprint: str, params: Mapping[str, Any] | None = None) -> RunCheckpoint:
        """Start checkpointing a new run."""
        path = self.run_path(run_id)
        if (path / MANIFEST_FILE).exists():
            raise PipelineError(f"run {run_id} already exists in {self.directory}", details={"run_id": run_id})
        now = time.time()
        manifest = {
            "run_id": run_id,
            "pipeline": pipeline,
            "fingerprint": fingerprint,
            "params": to_jsonable(dict(params or {})),
            "status": "running",
            "attempt": 1,
            "started_at": now,
            "updated_at": now,
            "completed": {},
        }
        path.mkdir(parents=True, exist_ok=True)
        write_json(path / MANIFEST_FILE, manifest)
        return RunCheckpoint(path, manifest)

    def open(self, run_id: str) -> RunCheckpoint:
        """Re-open an existing run for resuming."""
        path = self.run_path(run_id)
        if not (path / MANIFEST_FILE).exists():
            known = [m["run_id"] for m in self.list_runs()][:5]
            raise PipelineError(
                f"no checkpointed run {run_id!r} in {self.directory}",
                details={"run_id": run_id, "recent_runs": known},
            )
        return RunCheckpoint(path, read_json(path / MANIFEST_FILE))

    def open_or_create(self, run_id: str, *, pipeline: str, fingerprint: str, params: Mapping[str, Any] | None = None) -> RunCheckpoint:
        if self.exists(run_id):
            return self.open(run_id)
        return self.create(run_id, pipeline=pipeline, fingerprint=fingerprint, params=params)

    def list_runs(self, pipeline: str | None = None, *, status: str | None = None) -> list[dict[str, Any]]:
        """Manifests of stored runs, newest first."""
        if not self.directory.exists():
            return []
        manifests = []
        for manifest_path in self.directory.glob(f"*/{MANIFEST_FILE}"):
            try:
                manifest = read_json(manifest_path)
            except PipelineError:
                continue
            if pipeline is not None and manifest.get("pipeline") != pipeline:
                continue
            if status is not None and manifest.get("status") != status:
                continue
            manifests.append(manifest)
        manifests.sort(key=lambda m: m.get("started_at", 0.0), reverse=True)
        return manifests

    def latest(self, pipeline: str | None = None, *, status: str | None = None) -> RunCheckpoint | None:
        """Most recent run, optionally of one pipeline and in one status (e.g. ``failed``)."""
        runs = self.list_runs(pipeline, status=status)
        return self.open(runs[0]["run_id"]) if runs else None

    def delete(self, run_id: str) -> bool:
        path = self.run_path(run_id)
        if not path.exists():
            return False
        shutil.rmtree(path)
        return True

    def prune(self, *, keep: int = 10, pipeline: str | None = None) -> list[str]:
        """Delete all but the ``keep`` newest runs (per pipeline); returns deleted ids."""
        by_pipeline: dict[str, list[dict[str, Any]]] = {}
        for manifest in self.list_runs(pipeline):
            by_pipeline.setdefault(manifest.get("pipeline", ""), []).append(manifest)
        deleted: list[str] = []
        for manifests in by_pipeline.values():
            for manifest in manifests[keep:]:
                if manifest.get("status") == "running":
                    continue
                if self.delete(manifest["run_id"]):
                    deleted.append(manifest["run_id"])
        return deleted
