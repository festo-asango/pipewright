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
