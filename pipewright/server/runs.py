"""Pipeline runs started through the API, executed in background threads.

Each run gets its run id before its thread starts, so ``POST
/api/pipelines/{name}/runs`` can answer immediately.  Runs are recorded in
the catalog by a :class:`~pipewright.catalog.CatalogRecorder` and their
events are forwarded to the :class:`~.events.EventHub` for SSE clients.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from ..core.context import RunContext
from ..core.errors import ConfigError
from ..core.events import Event
from ..core.config import Settings

if TYPE_CHECKING:
    from ..catalog import Catalog
    from .events import EventHub

log = logging.getLogger("pipewright.server")
EXECUTORS = ("sequential", "threaded")


@dataclass
class ActiveRun:
    """State of a run started by this server process."""

    run_id: str
    pipeline: str
    path: str
    params: dict[str, Any]
    status: str = "queued"
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    error: str | None = None
    result: dict[str, Any] | None = None
    thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def done(self) -> bool:
        return self.finished_at is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "pipeline": self.pipeline,
            "path": self.path,
            "params": self.params,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "result": self.result,
        }


class RunManager:
    """Starts pipeline runs in threads and keeps track of them."""

    def __init__(self, settings: Settings, catalog: "Catalog", hub: "EventHub | None" = None, *, max_concurrent: int = 4, keep: int = 200) -> None:
        self.settings = settings
        self.catalog = catalog
        self.hub = hub
        self.keep = keep
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._lock = threading.Lock()
        self._runs: dict[str, ActiveRun] = {}

    def start(
        self,
        path: str | Path,
        params: Mapping[str, Any] | None = None,
        *,
        executor: str = "sequential",
        select: list[str] | None = None,
        use_cache: bool = True,
    ) -> ActiveRun:
        """Load and validate the pipeline at ``path``, then run it in the background."""
        from ..pipeline import load_pipeline

        if executor not in EXECUTORS:
            raise ConfigError(f"unknown executor {executor!r}; use one of {', '.join(EXECUTORS)}", details={"executor": executor})
        pipeline = load_pipeline(path)
        values = pipeline.resolve_params(dict(params or {}))
        ctx = RunContext(workdir=Path(path).parent)
        run = ActiveRun(ctx.run_id, pipeline.name, str(path), dict(values))
        run.thread = threading.Thread(
            target=self._execute,
            args=(run, pipeline, ctx, executor, select, use_cache),
            name=f"pipewright-run-{ctx.run_id}",
            daemon=True,
        )
        with self._lock:
            self._runs[run.run_id] = run
            self._prune()
        run.thread.start()
        return run

    def _execute(self, run: ActiveRun, pipeline: Any, ctx: RunContext, executor: str, select: list[str] | None, use_cache: bool) -> None:
        from ..catalog import CatalogRecorder
        from ..pipeline import run_pipeline

        forward = ctx.events.subscribe("*", self._forward)
        try:
            with self._slots, CatalogRecorder(self.catalog, ctx.events, default_pipeline=pipeline.name) as recorder:
                run.status = "running"
                result = run_pipeline(
                    pipeline,
                    run.params,
                    executor=executor,
                    max_workers=self.settings.max_workers,
                    cache_dir=self.settings.cache_dir if use_cache else None,
                    run_dir=self.settings.runs_dir,
                    select=select or None,
                    ctx=ctx,
                )
                for error in recorder.errors:
                    log.warning("catalog recording failed for run %s: %s", run.run_id, error)
            run.status = result.status.value
            run.error = result.error
            run.result = result.to_dict()
        except Exception as exc:
            log.exception("run %s of %s failed to start", run.run_id, run.pipeline)
            run.status = "failed"
            run.error = str(exc)
            if self.hub is not None:
                self.hub.publish("run.error", {"run_id": run.run_id, "pipeline": run.pipeline, "error": run.error})
        finally:
            forward.cancel()
            run.finished_at = time.time()

    def _forward(self, event: Event) -> None:
        if self.hub is not None:
            self.hub.publish(event.kind, event.payload)

    def _prune(self) -> None:
        finished = [r for r in self._runs.values() if r.done]
        for run in finished[: max(len(self._runs) - self.keep, 0)]:
            del self._runs[run.run_id]

    def get(self, run_id: str) -> ActiveRun | None:
        with self._lock:
            return self._runs.get(run_id)

    def list(self, *, active_only: bool = False) -> list[ActiveRun]:
        """Runs started by this process, newest first."""
        with self._lock:
            runs = list(self._runs.values())
        if active_only:
            runs = [r for r in runs if not r.done]
        return sorted(runs, key=lambda r: r.started_at, reverse=True)

    def wait(self, run_id: str, timeout: float | None = None) -> ActiveRun | None:
        """Block until the run finishes (or ``timeout``); ``None`` for unknown runs."""
        run = self.get(run_id)
        if run is not None and run.thread is not None:
            run.thread.join(timeout)
        return run

    def shutdown(self, timeout: float = 10.0) -> None:
        """Wait up to ``timeout`` seconds in total for running pipelines."""
        deadline = time.monotonic() + timeout
        for run in self.list(active_only=True):
            if run.thread is not None:
                run.thread.join(max(deadline - time.monotonic(), 0))
