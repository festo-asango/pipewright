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


def run_pipeline_command(args: argparse.Namespace, app: "CliApp") -> int:
    """Run the pipeline and report the result; failed runs exit with status 1."""
    from ...core.context import RunContext
    from ...pipeline import plan_run, run_pipeline
    from ..progress import RunProgress

    pipeline = _load(app, args.pipeline)
    params = _params(args)
    if args.dry_run:
        if args.resume:
            raise UsageError("--dry-run cannot be combined with --resume")
        plan = plan_run(pipeline, params, select=args.select, exclude=args.exclude)
        app.output.emit(plan.to_dict(), plan.describe)
        return ExitCode.OK
    settings = app.settings
    settings.ensure_dirs()
    resume = _resume_id(app, pipeline, args.resume) if args.resume else None
    workdir = Path(pipeline.source_path).parent if pipeline.source_path else app.cwd
    ctx = RunContext(workdir=workdir, **({"run_id": resume} if resume else {}))
    recorder = None
    if not args.no_catalog:
        from ...catalog import CatalogRecorder

        if resume:
            _reopen_catalog_run(app, resume)
        recorder = CatalogRecorder(app.catalog, ctx.events, default_pipeline=pipeline.name)
    progress = None
    if not (args.no_progress or app.output.json_mode):
        progress = RunProgress.for_output(ctx.events, app.output, verbose=args.verbose)
    try:
        result = run_pipeline(
            pipeline,
            # A resumed run reuses the parameters of the original run unless new ones are given.
            params if (params or not resume) else None,
            executor=args.executor,
            max_workers=args.workers or settings.max_workers,
            cache_dir=None if args.no_cache else settings.cache_dir,
            run_dir=settings.runs_dir,
            select=args.select,
            exclude=args.exclude,
            ctx=ctx,
            fail_fast=args.fail_fast,
            resume=resume,
        )
    finally:
        if progress is not None:
            progress.close()
        if recorder is not None:
            recorder.detach()
    if recorder is not None and recorder.errors:
        for kind, message in recorder.errors[:3]:
            app.output.warn(f"could not record {kind} in the catalog: {message}")
    _report(app, args, result)
    return ExitCode.OK if result.ok else ExitCode.FAILURE


def _reopen_catalog_run(app: "CliApp", run_id: str) -> None:
    """Mark a finished catalog run as running again so its new outcome is recorded."""
    import dataclasses

    from ...catalog import RunStatus

    record = app.catalog.runs.find_run(run_id)
    if record is not None and record.status.is_terminal:
        app.catalog.runs.save_run(dataclasses.replace(record, status=RunStatus.RUNNING, error=None, finished_at=None))


def _report(app: "CliApp", args: argparse.Namespace, result: Any) -> None:
    out = app.output
    shown = args.show_output
    if out.json_mode:
        data = result.to_dict(include_outputs=False)
        if shown:
            data["output"] = {"step": shown, "rows": result.output(shown)}
        out.json(data)
        return
    out.print(result.summary())
    if result.failed:
        out.print(f"resume with: pipewright run {args.pipeline} --resume {result.run_id}", err=True)
    if shown:
        out.print()
        out.table(result.output(shown), title=f"output of {shown}", max_rows=50)


@command("plan", help="show what a pipeline run would do", order=21)
def plan_command(parser: argparse.ArgumentParser) -> Any:
    _add_selection(parser)
    parser.add_argument("--format", choices=PLAN_FORMATS, default="text", help="text plan or a diagram (dot, mermaid)")
    parser.add_argument("--validate", action="store_true", help="also check component options and report problems")
    return plan_pipeline_command


def plan_pipeline_command(args: argparse.Namespace, app: "CliApp") -> int:
    """Print the execution plan or a diagram of the pipeline."""
    from ...pipeline import plan_run, to_dot, to_mermaid, validate_pipeline

    pipeline = _load(app, args.pipeline)
    if args.validate:
        report = validate_pipeline(pipeline)
        for problem in report.warnings:
            app.output.warn(str(problem))
        report.raise_for_errors()
    if args.format == "dot":
        app.output.emit({"format": "dot", "diagram": to_dot(pipeline)}, lambda: to_dot(pipeline).rstrip("\n"))
        return ExitCode.OK
    if args.format == "mermaid":
        app.output.emit({"format": "mermaid", "diagram": to_mermaid(pipeline)}, lambda: to_mermaid(pipeline).rstrip("\n"))
        return ExitCode.OK
    plan = plan_run(pipeline, _params(args), select=args.select, exclude=args.exclude, validate=False)
    app.output.emit(plan.to_dict(), plan.describe)
    return ExitCode.OK
