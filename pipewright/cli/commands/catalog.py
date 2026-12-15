"""``pipewright catalog``: datasets, runs and lineage in the metadata catalog.

::

    pipewright catalog datasets list [--tag finance] [--like 'sales_*']
    pipewright catalog datasets register sales --location data/sales.csv --tag finance --snapshot
    pipewright catalog datasets show sales
    pipewright catalog datasets remove sales
    pipewright catalog runs list [--pipeline orders] [--status failed] [--limit 20]
    pipewright catalog runs show RUN_ID
    pipewright catalog lineage sales --downstream --depth 2 [--format dot]

The catalog file is ``settings.catalog_path`` (default
``<home>/catalog.sqlite3``).
"""

from __future__ import annotations

import argparse
import datetime as _dt
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.schema import Schema
from ...core.table import Table
from ..args import add_input_options, input_from_args, non_negative_int, positive_int
from ..errors import ExitCode, UsageError
from ..registry import command, subcommands

if TYPE_CHECKING:
    from ..app import CliApp


@command("catalog", help="inspect and edit the metadata catalog", order=60)
def catalog_command(parser: argparse.ArgumentParser) -> Any:
    groups = subcommands(parser, dest="catalog_command", title="catalog commands")

    datasets = subcommands(groups.add("datasets", help="registered datasets"), dest="datasets_command", title="dataset commands")
    listing = datasets.add("list", help="list datasets", handler=list_datasets, aliases=["ls"])
    listing.add_argument("--tag", help="only datasets with this tag")
    listing.add_argument("--owner", help="only datasets of this owner")
    listing.add_argument("--format", dest="dataset_format", help="only datasets in this format")
    listing.add_argument("--like", metavar="PATTERN", help="name pattern with * wildcards")
    listing.add_argument("--search", metavar="QUERY", help="full catalog search (name, description, tags, columns)")
    datasets.add("show", help="show a dataset with its latest version and lineage", handler=show_dataset).add_argument("name")
    register = datasets.add("register", help="register (or update) a dataset", handler=register_dataset)
    register.add_argument("name")
    register.add_argument("--location", help="where the data lives (path or URL)")
    register.add_argument("--format", dest="dataset_format", help="data format (default: detected from the location)")
    register.add_argument("--tag", dest="tags", action="append", default=[], help="tag (repeatable)")
    register.add_argument("--owner", default="")
    register.add_argument("--description", default="")
    register.add_argument("--infer-schema", action="store_true", help="read the data and store its schema")
    register.add_argument("--snapshot", action="store_true", help="read the data and record a version (row count, hash, stats)")
    register.add_argument("--update", action="store_true", help="update the dataset if it is already registered")
    add_input_options(register)
    datasets.add("remove", help="remove a dataset (lineage is kept)", handler=remove_dataset, aliases=["rm"]).add_argument("name")

    runs = subcommands(groups.add("runs", help="recorded pipeline runs"), dest="runs_command", title="run commands")
    run_list = runs.add("list", help="list runs, newest first", handler=list_runs, aliases=["ls"])
    run_list.add_argument("--pipeline", help="only runs of this pipeline")
    run_list.add_argument("--status", action="append", help="only runs in this status (repeatable)")
    run_list.add_argument("--since", metavar="ISO_TIME", help="only runs started at or after this time")
    run_list.add_argument("--limit", type=positive_int, default=20, help="number of runs (default: 20)")
    runs.add("show", help="show a run and its steps", handler=show_run).add_argument("run_id")

    lineage = groups.add("lineage", help="upstream and downstream datasets", handler=show_lineage)
    lineage.add_argument("dataset")
    direction = lineage.add_mutually_exclusive_group()
    direction.add_argument("--upstream", action="store_true", help="only what the dataset is derived from")
    direction.add_argument("--downstream", action="store_true", help="only what is derived from the dataset")
    lineage.add_argument("--depth", type=non_negative_int, metavar="N", help="stop after N hops")
    lineage.add_argument("--format", choices=("text", "dot"), default="text", help="text listing or a Graphviz diagram")
    return None


def _when(value: Any) -> str:
    """A timestamp to the second, in the catalog's (UTC) time."""
    if isinstance(value, str) and value:
        try:
            value = _dt.datetime.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(value, _dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return "" if value is None else str(value)


# Datasets


def list_datasets(args: argparse.Namespace, app: "CliApp") -> int:
    catalog = app.catalog
    if args.search:
        hits = catalog.search(args.search)
        records = [hit.dataset for hit in hits]
    else:
        records = catalog.datasets.list(owner=args.owner, format=args.dataset_format, tag=args.tag, name_like=args.like)
    if app.output.json_mode:
        app.output.json([r.to_dict() for r in records])
        return ExitCode.OK
    rows = [
        {"name": r.name, "format": r.format, "location": r.location, "tags": ", ".join(r.tags), "owner": r.owner, "updated": _when(r.updated_at)}
        for r in records
    ]
    schema = Schema.of(name="string", format="string", location="string", tags="string", owner="string", updated="string")
    app.output.table(Table(schema, rows), "text", null="")
    return ExitCode.OK


def show_dataset(args: argparse.Namespace, app: "CliApp") -> int:
    info = app.catalog.describe_dataset(args.name)
    out = app.output
    if out.json_mode:
        out.json(info)
        return ExitCode.OK
    out.key_values(
        [
            ("location", info["location"] or None),
            ("format", info["format"] or None),
            ("owner", info["owner"] or None),
            ("tags", ", ".join(info["tags"]) or None),
            ("description", info["description"] or None),
            ("updated", _when(info["updated_at"])),
        ],
        title=info["name"],
    )
    schema = info.get("schema")
    if schema:
        out.print()
        out.print(out.style("schema", bold=True))
        for field in schema["fields"]:
            out.print(f"  {field['name']}: {field['type']}" + ("" if field.get("nullable", True) else " not null"))
    latest = info.get("latest_version")
    if latest:
        out.print()
        out.key_values(
            [("version", latest["version"]), ("rows", latest["row_count"]), ("hash", latest["content_hash"]), ("created", _when(latest["created_at"]))],
            title="latest version",
        )
    lineage = info["lineage"]
    if lineage["upstream"] or lineage["downstream"]:
        out.print()
        out.key_values(
            [("upstream", ", ".join(lineage["upstream"]) or None), ("downstream", ", ".join(lineage["downstream"]) or None)],
            title="lineage",
        )
    return ExitCode.OK


def register_dataset(args: argparse.Namespace, app: "CliApp") -> int:
    catalog = app.catalog
    if catalog.datasets.exists(args.name) and not args.update:
        raise UsageError(f"dataset {args.name!r} is already registered; pass --update to change it", details={"dataset": args.name})
    location = args.location or ""
    fmt = args.dataset_format or ""
    table = None
    if args.infer_schema or args.snapshot:
        if not location:
            raise UsageError("--infer-schema and --snapshot need --location")
        table = input_from_args(args, location)
    if location and not fmt:
        from ...io import detect_format
        from ...io.paths import is_url

        fmt = detect_format(location)
        if not is_url(location):
            location = str(Path(location).expanduser().resolve())
    record = catalog.datasets.register(
        args.name,
        location=location,
        format=fmt,
        schema=table.schema if table is not None and args.infer_schema else None,
        tags=args.tags,
        owner=args.owner,
        description=args.description,
        exist_ok=args.update,
    )
    version = catalog.datasets.snapshot(args.name, table) if args.snapshot and table is not None else None
    data = {"dataset": record.to_dict(), "version": version.to_dict() if version is not None else None}
    suffix = f" (version {version.version}, {version.row_count} rows)" if version is not None else ""
    app.output.emit(data, f"registered {record.name}{suffix}")
    return ExitCode.OK


def remove_dataset(args: argparse.Namespace, app: "CliApp") -> int:
    app.catalog.datasets.delete(args.name)
    app.output.emit({"removed": args.name}, f"removed {args.name}")
    return ExitCode.OK


# Runs


def list_runs(args: argparse.Namespace, app: "CliApp") -> int:
    records = app.catalog.runs.list_runs(pipeline=args.pipeline, status=args.status, since=args.since, limit=args.limit)
    if app.output.json_mode:
        app.output.json([r.to_dict() for r in records])
        return ExitCode.OK
    rows = [
        {
            "run_id": r.run_id,
            "pipeline": r.pipeline,
            "status": app.output.status(r.status.value),
            "started": _when(r.started_at),
            "duration": None if r.duration is None else round(r.duration, 3),
            "error": r.error,
        }
        for r in records
    ]
    schema = Schema.of(run_id="string", pipeline="string", status="string", started="string", duration="float", error="string")
    app.output.table(Table(schema, rows), "text", null="")
    return ExitCode.OK


def show_run(args: argparse.Namespace, app: "CliApp") -> int:
    catalog = app.catalog
    run = catalog.runs.get_run(args.run_id)
    steps = catalog.runs.steps(args.run_id)
    datasets = catalog.lineage.datasets_of_run(args.run_id)
    out = app.output
    if out.json_mode:
        out.json({**run.to_dict(), "steps": [s.to_dict() for s in steps], "datasets": datasets})
        return ExitCode.OK
    out.key_values(
        [
            ("pipeline", run.pipeline),
            ("status", out.status(run.status.value)),
            ("started", _when(run.started_at)),
            ("finished", _when(run.finished_at) or None),
            ("duration", None if run.duration is None else f"{run.duration:.3f}s"),
            ("params", ", ".join(f"{k}={v}" for k, v in run.params.items()) or None),
            ("error", run.error),
        ],
        title=f"run {run.run_id}",
    )
    if steps:
        rows = [
            {
                "step": s.step,
                "status": out.status(s.status.value),
                "attempts": s.attempts,
                "rows_in": s.rows_in,
                "rows_out": s.rows_out,
                "duration": None if s.duration is None else round(s.duration, 3),
                "error": s.error,
            }
            for s in steps
        ]
        schema = Schema.of(step="string", status="string", attempts="int", rows_in="int", rows_out="int", duration="float", error="string")
        out.print()
        out.table(Table(schema, rows), "text", footer=False, null="-")
    return ExitCode.OK


# Lineage


def show_lineage(args: argparse.Namespace, app: "CliApp") -> int:
    catalog = app.catalog
    graph = catalog.lineage.graph()
    if args.dataset not in graph:
        catalog.datasets.get(args.dataset)  # raises NotFoundError for unknown datasets
        data = {"dataset": args.dataset, "upstream": {}, "downstream": {}, "producers": [], "consumers": []}
        app.output.emit(data, f"{args.dataset}: no recorded lineage")
        return ExitCode.OK
    upstream = {} if args.downstream else graph.upstream(args.dataset, depth=args.depth)
    downstream = {} if args.upstream else graph.downstream(args.dataset, depth=args.depth)
    if args.format == "dot":
        from ...catalog import LineageGraph

        keep = {args.dataset, *upstream, *downstream}
        subgraph = LineageGraph(e for e in graph.edges if e.source in keep and e.target in keep)
        app.output.emit({"format": "dot", "diagram": subgraph.to_dot(highlight=[args.dataset])}, lambda: subgraph.to_dot(highlight=[args.dataset]).rstrip("\n"))
        return ExitCode.OK
    data = {
        "dataset": args.dataset,
        "upstream": upstream,
        "downstream": downstream,
        "producers": graph.producers(args.dataset),
        "consumers": graph.consumers(args.dataset),
    }
    if app.output.json_mode:
        app.output.json(data)
        return ExitCode.OK
    out = app.output
    out.print(out.style(args.dataset, bold=True))
    for label, hops in (("upstream", upstream), ("downstream", downstream)):
        if (label == "upstream" and args.downstream) or (label == "downstream" and args.upstream):
            continue
        out.print(f"  {label}:" + ("" if hops else " (none)"))
        for name, distance in hops.items():
            out.print(f"    {'  ' * (distance - 1)}{name} ({distance} hop{'s' if distance != 1 else ''})")
    for label in ("producers", "consumers"):
        if data[label]:
            out.print(f"  {label}: {', '.join(data[label])}")
    return ExitCode.OK
