"""``pipewright run`` and ``pipewright plan``.

``run`` executes a pipeline with live progress, checkpoints every completed
step under ``<home>/runs`` (so ``--resume RUN_ID`` can continue a failed
run), reuses cached step outputs under ``<home>/cache`` and records the run
and its steps in the catalog.  ``plan`` shows what a run would do, as text
or as a Graphviz / Mermaid diagram.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..args import positive_int
from ..errors import ExitCode, UsageError
from ..registry import command

if TYPE_CHECKING:
    from ...pipeline import Pipeline
    from ..app import CliApp

PLAN_FORMATS = ("text", "dot", "mermaid")


def _add_selection(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("pipeline", help="pipeline file, or the name of a file in the pipelines directory")
    parser.add_argument(
        "-p", "--param", dest="params", action="append", default=[], metavar="NAME=VALUE",
        help="value for a pipeline parameter (repeatable)",
    )
    parser.add_argument(
        "--select", action="append", metavar="SELECTOR",
        help="steps to run: an id, '+id' (with upstream), 'id+' (with downstream), 'tag:x', 'kind:sink' (repeatable)",
    )
    parser.add_argument("--exclude", action="append", metavar="SELECTOR", help="steps to leave out (repeatable)")


def _load(app: "CliApp", reference: str) -> "Pipeline":
    from ...pipeline import load_pipeline

    return load_pipeline(app.resolve_pipeline(reference), validate=False)


def _params(args: argparse.Namespace) -> dict[str, str]:
    from ...pipeline import parse_param_assignments

    return parse_param_assignments(args.params)


@command("run", help="run a pipeline", order=20)
def run_command(parser: argparse.ArgumentParser) -> Any:
    _add_selection(parser)
    parser.add_argument("--executor", choices=("sequential", "threaded"), default="sequential", help="how steps are scheduled")
    parser.add_argument("--workers", type=positive_int, metavar="N", help="threads for the threaded executor (default: settings.max_workers)")
    parser.add_argument("--dry-run", action="store_true", help="show the execution plan without running anything")
    parser.add_argument("--resume", metavar="RUN_ID", help="continue a failed run from its checkpoints ('latest' for the most recent failure)")
    parser.add_argument("--no-cache", action="store_true", help="ignore and do not update cached step outputs")
    parser.add_argument("--fail-fast", action="store_true", default=None, help="stop the whole run at the first failed step")
    parser.add_argument("--no-progress", action="store_true", help="do not display progress on standard error")
    parser.add_argument("--no-catalog", action="store_true", help="do not record the run in the catalog")
    parser.add_argument("--show-output", metavar="STEP", help="print the output table of STEP after the run")
    parser.add_argument("-v", "--verbose", action="store_true", help="also report step starts and skipped steps")
    return run_pipeline_command


def _resume_id(app: "CliApp", pipeline: "Pipeline", requested: str) -> str:
    if requested != "latest":
        return requested
    from ...pipeline import RunStore

    latest = RunStore(app.settings.runs_dir).latest(pipeline.name, status="failed")
    if latest is None:
        raise UsageError(f"no failed run of pipeline {pipeline.name!r} to resume", details={"pipeline": pipeline.name})
    return latest.run_id
