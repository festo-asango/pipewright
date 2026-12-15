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

    def _pipeline_path(self, name: str) -> Path:
        if _NAME_RE.match(name):
            for suffix in ("", *PIPELINE_SUFFIXES):
                path = self.pipelines_dir / f"{name}{suffix}"
                if path.is_file() and path.suffix.lower() in PIPELINE_SUFFIXES:
                    return path
        raise NotFoundError("pipeline", name, [p.stem for p in self._pipeline_files()])

    def _pipeline_files(self) -> list[Path]:
        if not self.pipelines_dir.is_dir():
            return []
        return sorted(p for p in self.pipelines_dir.iterdir() if p.is_file() and p.suffix.lower() in PIPELINE_SUFFIXES)

    def list_pipelines(self, request: Request) -> Response:
        from ..pipeline import load_pipeline

        items = []
        for path in self._pipeline_files():
            entry: dict[str, Any] = {"name": path.stem, "file": path.name}
            try:
                pipeline = load_pipeline(path, validate=False)
            except (PipewrightError, OSError) as exc:
                entry["error"] = str(exc)
            else:
                entry.update(title=pipeline.name, description=pipeline.description, steps=len(pipeline.steps), params=sorted(pipeline.params))
            items.append(entry)
        return Response.json({"pipelines": items, "directory": str(self.pipelines_dir)})

    def show_pipeline(self, request: Request) -> Response:
        from ..pipeline import load_pipeline, parse_param_assignments, plan_run, to_mermaid

        path = self._pipeline_path(request.params["name"])
        pipeline = load_pipeline(path)
        params = parse_param_assignments(request.args("param"))
        plan = plan_run(pipeline, params)
        return Response.json(
            {
                "name": request.params["name"],
                "file": path.name,
                "definition": pipeline.to_dict(),
                "plan": plan.to_dict(),
                "mermaid": to_mermaid(pipeline),
            }
        )

    def start_run(self, request: Request) -> Response:
        body = request.json(required=False)
        params = body.get("params") or {}
        select = body.get("select") or []
        if not isinstance(params, dict) or not isinstance(select, list):
            raise HTTPError(400, "'params' must be an object and 'select' a list", code="bad_request")
        path = self._pipeline_path(request.params["name"])
        run = self.runs.start(path, params, executor=str(body.get("executor", "sequential")), select=[str(s) for s in select], use_cache=bool(body.get("cache", True)))
        links = {"run": f"/api/runs/{run.run_id}", "events": "/api/events?pattern=*"}
        return Response.json({"run_id": run.run_id, "pipeline": run.pipeline, "status": run.status, "links": links}, 202, {"Location": links["run"]})

    def list_runs(self, request: Request) -> Response:
        records = self.catalog.runs.list_runs(
            pipeline=request.arg("pipeline"),
            status=request.args("status") or None,
            limit=request.arg("limit", 50, int),
        )
        active = [run.to_dict() for run in self.runs.list(active_only=True)]
        return Response.json({"runs": [r.to_dict() for r in records], "active": active})

    def show_run(self, request: Request) -> Response:
        run_id = request.params["run_id"]
        record = self.catalog.runs.find_run(run_id)
        active = self.runs.get(run_id)
        if record is None:
            if active is None:
                raise NotFoundError("run", run_id)
            return Response.json({**active.to_dict(), "steps": [], "datasets": {}})
        data = record.to_dict()
        data["steps"] = [s.to_dict() for s in self.catalog.runs.steps(run_id)]
        data["datasets"] = self.catalog.lineage.datasets_of_run(run_id)
        if active is not None:
            data["live_status"] = active.status
        return Response.json(data)

    def list_datasets(self, request: Request) -> Response:
        search = request.arg("q")
        if search:
            records = [hit.dataset for hit in self.catalog.search(search)]
        else:
            records = self.catalog.datasets.list(tag=request.arg("tag"), owner=request.arg("owner"))
        return Response.json({"datasets": [r.to_dict() for r in records]})

    def show_dataset(self, request: Request) -> Response:
        return Response.json(self.catalog.describe_dataset(request.params["name"]))

    def _read_dataset(self, name: str, limit: int | None = None) -> Any:
        record = self.catalog.datasets.get(name)
        if not record.location:
            raise ConfigError(f"dataset {name!r} has no location to read from", details={"dataset": name})
        return read_input(record.location, record.format or None, limit=limit)

    def preview_dataset(self, request: Request) -> Response:
        rows = min(max(request.arg("rows", 20, int), 1), MAX_ROWS)
        table = self._read_dataset(request.params["name"], limit=rows)
        return Response.json({"dataset": request.params["name"], **_table_payload(table, rows)})

    def lineage(self, request: Request) -> Response:
        name = request.params["name"]
        direction = request.arg("direction", "both")
        if direction not in ("both", "upstream", "downstream"):
            raise HTTPError(400, "direction must be both, upstream or downstream", code="bad_parameter")
        depth = request.arg("depth", None, int)
        graph = self.catalog.lineage.graph()
        if name not in graph:
            self.catalog.datasets.get(name)
            return Response.json({"dataset": name, "upstream": {}, "downstream": {}, "producers": [], "consumers": [], "edges": []})
        upstream = graph.upstream(name, depth=depth) if direction != "downstream" else {}
        downstream = graph.downstream(name, depth=depth) if direction != "upstream" else {}
        keep = {name, *upstream, *downstream}
        edges = [e.to_dict() for e in graph.edges if e.source in keep and e.target in keep]
        return Response.json(
            {
                "dataset": name,
                "upstream": upstream,
                "downstream": downstream,
                "producers": graph.producers(name),
                "consumers": graph.consumers(name),
                "edges": edges,
            }
        )

    def query(self, request: Request) -> Response:
        """Run ``{"sql", "params", "max_rows"}`` over the catalog datasets the SQL names."""
        from ..sql import Database
        from ..sql.lexer import TokenType, tokenize

        body = request.json()
        sql = body.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            raise HTTPError(400, "'sql' must be a non-empty string", code="bad_request")
        limit = min(int(body.get("max_rows", MAX_ROWS)), MAX_ROWS)
        params = body.get("params")
        if params is not None and not isinstance(params, (dict, list)):
            raise HTTPError(400, "'params' must be an object (named) or a list (positional)", code="bad_request")
        mentioned = {str(t.value).lower() for t in tokenize(sql) if t.type is TokenType.IDENT}
        tables = {r.name: self._read_dataset(r.name) for r in self.catalog.datasets.list() if r.name.lower() in mentioned and r.location}
        started = time.perf_counter()
        result = Database(tables).query(sql, params)
        elapsed = round(time.perf_counter() - started, 6)
        return Response.json({**_table_payload(result, limit), "tables": sorted(tables), "elapsed": elapsed})

    def validate(self, request: Request) -> Response:
        """Validate ``dataset`` (a catalog name) or ``location`` against ``rules`` or ``contract``."""
        from ..validate import Contract, Suite, Validator

        body = request.json()
        if body.get("dataset"):
            name = str(body["dataset"])
            table = self._read_dataset(name)
        elif body.get("location"):
            name = str(body["location"])
            table = read_input(name, body.get("format"))
        else:
            raise HTTPError(400, "give 'dataset' (a catalog name) or 'location'", code="bad_request")
        if "contract" in body:
            suite = Contract.from_dict(body["contract"], origin="request").suite()
        elif "rules" in body:
            suite = Suite.from_config({"rules": body["rules"]} if isinstance(body["rules"], list) else body["rules"], name=str(body.get("name", "api")))
        else:
            raise HTTPError(400, "give 'rules' (a list or suite object) or 'contract'", code="bad_request")
        fail_on = str(body.get("fail_on", "error"))
        report = Validator(suite, fail_on=fail_on, dataset=name).run(table)
        return Response.json({**report.to_dict(), "passes": report.passes(fail_on)})

    def schedules(self, request: Request) -> Response:
        from ..scheduler import JsonFileJobStore, Scheduler

        if self.jobs_path is None or not Path(self.jobs_path).exists():
            return Response.json({"jobs": []})
        scheduler = Scheduler(JsonFileJobStore(self.jobs_path))
        return Response.json({"jobs": scheduler.status()})

    def events(self, request: Request) -> Response:
        """Stream run events; ``?pattern=step.*`` filters, ``Last-Event-ID`` resumes."""
        last = request.header("last-event-id") or request.arg("since")
        try:
            last_id = int(last) if last else None
        except ValueError as exc:
            raise HTTPError(400, f"invalid Last-Event-ID {last!r}", code="bad_parameter") from exc
        subscription = self.hub.subscribe(request.arg("pattern", "*"), last_event_id=last_id)
        heartbeat = float(self.settings.extra.get("server_heartbeat", 15.0))
        return Response.event_stream(subscription.frames(heartbeat=heartbeat, limit=request.arg("limit", None, int)))
