"""Job stores: where job definitions and their runtime state live.

:class:`MemoryJobStore` keeps everything in process; :class:`JsonFileJobStore`
persists to a single JSON document written atomically (temporary file plus
``os.replace``) so a crash never leaves a half-written file behind.
"""

from __future__ import annotations

import abc
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from ..core.errors import DuplicateError, NotFoundError, PipewrightError, SchedulerError
from .jobs import Job, JobState

FILE_FORMAT = "pipewright-jobs"
FILE_VERSION = 1


class JobStore(abc.ABC):
    """Interface shared by all job stores.

    Subclasses implement the five primitive operations; validation, lookups
    with helpful errors and filtering are provided here.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()

    # -- primitives -------------------------------------------------------------

    @abc.abstractmethod
    def _load_job(self, job_id: str) -> Job | None: ...

    @abc.abstractmethod
    def _put_job(self, job: Job) -> None: ...

    @abc.abstractmethod
    def _delete_job(self, job_id: str) -> bool: ...

    @abc.abstractmethod
    def _job_ids(self) -> list[str]: ...

    @abc.abstractmethod
    def load_state(self, job_id: str) -> JobState:
        """State for ``job_id`` (a fresh :class:`JobState` if none was saved)."""

    @abc.abstractmethod
    def save_state(self, job_id: str, state: JobState) -> None:
        """Persist the runtime state of ``job_id``."""

    # -- public API -----------------------------------------------------------------

    def add(self, job: Job) -> Job:
        """Insert a new job; raises :class:`DuplicateError` if the id exists."""
        with self._lock:
            if self._load_job(job.id) is not None:
                raise DuplicateError(f"job {job.id!r} already exists", details={"job": job.id})
            self._put_job(job)
        return job

    def update(self, job: Job) -> Job:
        """Replace an existing job; raises :class:`NotFoundError` if missing."""
        with self._lock:
            if self._load_job(job.id) is None:
                raise NotFoundError("job", job.id, self._job_ids())
            self._put_job(job)
        return job

    def upsert(self, job: Job) -> Job:
        with self._lock:
            self._put_job(job)
        return job

    def remove(self, job_id: str) -> None:
        """Delete a job and its state; raises :class:`NotFoundError` if missing."""
        with self._lock:
            if not self._delete_job(job_id):
                raise NotFoundError("job", job_id, self._job_ids())

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._load_job(job_id)
            if job is None:
                raise NotFoundError("job", job_id, self._job_ids())
            return job

    def find(self, job_id: str) -> Job | None:
        with self._lock:
            return self._load_job(job_id)

    def list(self, *, enabled: bool | None = None, tag: str | None = None) -> list[Job]:
        """Jobs sorted by id, optionally filtered by enabled flag or tag."""
        with self._lock:
            jobs = [job for job in (self._load_job(i) for i in sorted(self._job_ids())) if job is not None]
        if enabled is not None:
            jobs = [job for job in jobs if job.enabled == enabled]
        if tag is not None:
            jobs = [job for job in jobs if tag in job.tags]
        return jobs

    def __contains__(self, job_id: object) -> bool:
        return isinstance(job_id, str) and self.find(job_id) is not None

    def __len__(self) -> int:
        with self._lock:
            return len(self._job_ids())


class MemoryJobStore(JobStore):
    """Non-persistent store backed by dictionaries."""

    def __init__(self, jobs: list[Job] | None = None) -> None:
        super().__init__()
        self._jobs: dict[str, Job] = {}
        self._states: dict[str, JobState] = {}
        for job in jobs or ():
            self.add(job)

    def _load_job(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def _put_job(self, job: Job) -> None:
        self._jobs[job.id] = job

    def _delete_job(self, job_id: str) -> bool:
        self._states.pop(job_id, None)
        return self._jobs.pop(job_id, None) is not None

    def _job_ids(self) -> list[str]:
        return list(self._jobs)

    def load_state(self, job_id: str) -> JobState:
        with self._lock:
            state = self._states.get(job_id)
            return JobState(**vars(state)) if state is not None else JobState()

    def save_state(self, job_id: str, state: JobState) -> None:
        with self._lock:
            self._states[job_id] = JobState(**vars(state))


class JsonFileJobStore(JobStore):
    """Store persisted as one JSON document.

    The file is read once at construction (or by :meth:`reload`) and
    rewritten after every change.  Set ``persist_state=False`` to keep runtime
    state in memory only, avoiding a write per tick for busy schedulers.
    """

    def __init__(self, path: str | os.PathLike[str], *, persist_state: bool = True, indent: int | None = 2) -> None:
        super().__init__()
        self.path = Path(path)
        self.persist_state = persist_state
        self.indent = indent
        self._jobs: dict[str, Job] = {}
        self._states: dict[str, JobState] = {}
        if self.path.exists():
            self.reload()

    def reload(self) -> None:
        """Re-read the file, replacing in-memory content."""
        with self._lock:
            try:
                document = json.loads(self.path.read_text(encoding="utf-8") or "{}")
            except json.JSONDecodeError as exc:
                raise SchedulerError(
                    f"job store {self.path} is not valid JSON: {exc.msg} (line {exc.lineno})",
                    details={"path": str(self.path)},
                ) from exc
            except OSError as exc:
                raise SchedulerError(f"cannot read job store {self.path}: {exc}", details={"path": str(self.path)}) from exc
            jobs, states = self._decode(document)
            self._jobs, self._states = jobs, states

    def _decode(self, document: Any) -> tuple[dict[str, Job], dict[str, JobState]]:
        if not isinstance(document, dict):
            raise SchedulerError(f"job store {self.path} must contain a JSON object", details={"path": str(self.path)})
        if document and document.get("format") != FILE_FORMAT:
            raise SchedulerError(
                f"{self.path} is not a pipewright job store (format {document.get('format')!r})",
                details={"path": str(self.path)},
            )
        version = document.get("version", FILE_VERSION)
        if version > FILE_VERSION:
            raise SchedulerError(
                f"job store {self.path} uses version {version}; this release reads up to {FILE_VERSION}",
                details={"path": str(self.path)},
            )
        jobs: dict[str, Job] = {}
        for index, entry in enumerate(document.get("jobs", [])):
            try:
                job = Job.from_dict(entry)
            except (PipewrightError, KeyError, TypeError) as exc:
                raise SchedulerError(
                    f"invalid job #{index} in {self.path}: {exc}", details={"path": str(self.path), "index": index}
                ) from exc
            if job.id in jobs:
                raise SchedulerError(f"job id {job.id!r} appears twice in {self.path}", details={"path": str(self.path)})
            jobs[job.id] = job
        states = {
            job_id: JobState.from_dict(data) for job_id, data in document.get("state", {}).items() if job_id in jobs
        }
        return jobs, states

    def _encode(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "format": FILE_FORMAT,
            "version": FILE_VERSION,
            "jobs": [self._jobs[job_id].to_dict() for job_id in sorted(self._jobs)],
        }
        if self.persist_state:
            document["state"] = {job_id: self._states[job_id].to_dict() for job_id in sorted(self._states)}
        return document

    def flush(self) -> None:
        """Write the current content atomically."""
        with self._lock:
            payload = json.dumps(self._encode(), indent=self.indent, sort_keys=False)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=str(self.path.parent))
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    stream.write(payload)
                    stream.write("\n")
                os.replace(temp_name, self.path)
            except OSError as exc:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
                raise SchedulerError(f"cannot write job store {self.path}: {exc}", details={"path": str(self.path)}) from exc

    def _load_job(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def _put_job(self, job: Job) -> None:
        self._jobs[job.id] = job
        self.flush()

    def _delete_job(self, job_id: str) -> bool:
        removed = self._jobs.pop(job_id, None) is not None
        self._states.pop(job_id, None)
        if removed:
            self.flush()
        return removed

    def _job_ids(self) -> list[str]:
        return list(self._jobs)

    def load_state(self, job_id: str) -> JobState:
        with self._lock:
            state = self._states.get(job_id)
            return JobState(**vars(state)) if state is not None else JobState()

    def save_state(self, job_id: str, state: JobState) -> None:
        with self._lock:
            if job_id not in self._jobs:
                return
            self._states[job_id] = JobState(**vars(state))
            if self.persist_state:
                self.flush()
