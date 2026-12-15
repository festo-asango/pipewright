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
