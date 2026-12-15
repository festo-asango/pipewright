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
