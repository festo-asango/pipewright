"""JSON endpoints under ``/api``.

====================================  ============================================
``GET  /api/health``                  liveness, version, uptime
``GET  /api/components``              registered components (``?kind=``, ``?details=1``)
``GET  /api/pipelines``               pipeline files in the pipelines directory
``GET  /api/pipelines/{name}``        definition and execution plan (``?param=k=v``)
``POST /api/pipelines/{name}/runs``   start a background run, answer ``202``
``GET  /api/runs``                    recorded runs (``?pipeline=&status=&limit=``)
``GET  /api/runs/{run_id}``           one run with its steps
``GET  /api/datasets``                catalog datasets (``?tag=&q=``)
``GET  /api/datasets/{name}``         a dataset with versions and lineage
``GET  /api/datasets/{name}/preview`` the first rows (``?rows=``)
``GET  /api/lineage/{name}``          upstream and downstream datasets
``POST /api/query``                   SQL over catalog datasets
``POST /api/validate``                check a dataset against rules or a contract
``GET  /api/schedules``               scheduled jobs and their state
``GET  /api/events``                  run events as server-sent events
====================================  ============================================
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import __version__
from ..cli.app import PIPELINE_SUFFIXES
from ..cli.args import read_input
from ..cli.commands.components import describe_entry, ensure_builtin_components
from ..core.errors import ConfigError, NotFoundError, PipewrightError
from ..core.registry import ALL_REGISTRIES
from ..core.config import Settings
from .messages import HTTPError, Request, Response
from .router import Router

if TYPE_CHECKING:
    from ..catalog import Catalog
    from .events import EventHub
    from .runs import RunManager

_NAME_RE = re.compile(r"^[A-Za-z0-9_][\w.\-]*$")
#: Rows returned by query and preview endpoints unless the request asks for fewer.
MAX_ROWS = 1000


def _flag(text: str) -> bool:
    return text.strip().lower() in ("1", "true", "yes", "on")


def _table_payload(table: Any, limit: int) -> dict[str, Any]:
    return {
        "columns": [{"name": f.name, "type": f.dtype.value} for f in table.schema],
        "rows": table.rows[:limit],
        "row_count": table.num_rows,
        "truncated": table.num_rows > limit,
    }


class Api:
    """The API handlers bound to one settings object, catalog and run manager."""

    def __init__(
        self,
        settings: Settings,
        catalog: "Catalog",
        runs: "RunManager",
        hub: "EventHub",
        *,
        pipelines_dir: Path,
        jobs_path: Path | None = None,
    ) -> None:
        self.settings = settings
        self.catalog = catalog
        self.runs = runs
        self.hub = hub
        self.pipelines_dir = Path(pipelines_dir)
        self.jobs_path = jobs_path
        self.started = time.time()

    def install(self, router: Router) -> Router:
        """Register every endpoint on ``router``."""
        for method, path, handler in (
            ("GET", "/api/health", self.health),
            ("GET", "/api/components", self.components),
            ("GET", "/api/pipelines", self.list_pipelines),
            ("GET", "/api/pipelines/{name}", self.show_pipeline),
            ("POST", "/api/pipelines/{name}/runs", self.start_run),
            ("GET", "/api/runs", self.list_runs),
            ("GET", "/api/runs/{run_id}", self.show_run),
            ("GET", "/api/datasets", self.list_datasets),
            ("GET", "/api/datasets/{name}", self.show_dataset),
            ("GET", "/api/datasets/{name}/preview", self.preview_dataset),
            ("GET", "/api/lineage/{name}", self.lineage),
            ("POST", "/api/query", self.query),
            ("POST", "/api/validate", self.validate),
            ("GET", "/api/schedules", self.schedules),
            ("GET", "/api/events", self.events),
        ):
            router.add(method, path, handler)
        return router

    def health(self, request: Request) -> Response:
        return Response.json(
            {
                "status": "ok",
                "version": __version__,
                "uptime": round(time.time() - self.started, 3),
                "active_runs": len(self.runs.list(active_only=True)),
                "event_subscribers": self.hub.subscriber_count,
            }
        )

    def components(self, request: Request) -> Response:
        """Names, aliases and modules; classes are imported only with ``?details=1``."""
        ensure_builtin_components()
        kind = request.arg("kind")
        if kind is not None and kind not in ALL_REGISTRIES:
            raise HTTPError(400, f"unknown component kind {kind!r}", code="bad_parameter", details={"kinds": sorted(ALL_REGISTRIES)})
        details = request.arg("details", False, _flag)
        kinds = [kind] if kind else sorted(ALL_REGISTRIES)
        entries = [
            describe_entry(k, ALL_REGISTRIES[k], name, load=details)
            for k in kinds
            for name in ALL_REGISTRIES[k].names()
        ]
        return Response.json({"components": entries, "count": len(entries)})
