"""``pipewright schedule``: run pipelines on a schedule.

Jobs are kept in a JSON job store under the home directory (setting
``jobs_file``, default ``<home>/schedules.json``)::

    pipewright schedule add example "0 6 * * mon-fri" --param min_amount=10
    pipewright schedule add hourly-sync "every 1h" --pipeline sync
    pipewright schedule list
    pipewright schedule next --count 5
    pipewright schedule run-due          # run whatever is due now, then exit (for cron)
    pipewright schedule daemon           # keep running and fire jobs on time

Each job runs :func:`run_scheduled_pipeline`, which runs the pipeline with
the project settings and records it in the catalog like ``pipewright run``.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.config import Settings
from ...core.schema import Schema
from ...core.table import Table
from ..args import parse_assignments, positive_int
from ..errors import ExitCode
from ..registry import command, subcommands

if TYPE_CHECKING:
    from ...scheduler import Job, Scheduler
    from ..app import CliApp

#: Import path of the job target, stored in every job created by the CLI.
PIPELINE_TARGET = "pipewright.cli.commands.schedule:run_scheduled_pipeline"
_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def run_scheduled_pipeline(pipeline: str, params: dict[str, Any] | None = None, config: str | None = None, executor: str = "sequential") -> dict[str, Any]:
    """Job target: run ``pipeline`` and record it in the catalog.

    Raises :class:`~pipewright.core.errors.StepFailed` when the run fails so
    the scheduler records the execution as failed.
    """
    from ...catalog import Catalog, CatalogRecorder
    from ...core.context import RunContext
    from ...pipeline import load_pipeline, run_pipeline

    settings = Settings.load(config)
    settings.ensure_dirs()
    loaded = load_pipeline(pipeline, validate=False)
    ctx = RunContext(workdir=Path(pipeline).parent)
    with Catalog(settings.catalog_file) as catalog, CatalogRecorder(catalog, ctx.events, default_pipeline=loaded.name):
        result = run_pipeline(
            loaded, params or {}, executor=executor, max_workers=settings.max_workers,
            cache_dir=settings.cache_dir, run_dir=settings.runs_dir, ctx=ctx,
        )
    result.raise_for_status()
    return {"run_id": result.run_id, "status": result.status.value, "steps": len(result.steps)}


def _scheduler(app: "CliApp", *, inline: bool = False) -> "Scheduler":
    from ...scheduler import InlineRunner, Scheduler, ThreadPoolRunner

    runner = InlineRunner() if inline else ThreadPoolRunner(max_workers=app.settings.max_workers)
    return Scheduler(app.job_store(), runner=runner)


@command("schedule", help="schedule pipeline runs", order=70)
def schedule_command(parser: argparse.ArgumentParser) -> Any:
    group = subcommands(parser, dest="schedule_command", title="schedule commands")
    add = group.add("add", help="schedule a pipeline", handler=add_job)
    add.add_argument("pipeline", help="pipeline file or name in the pipelines directory")
    add.add_argument("schedule", help="cron expression ('0 6 * * mon-fri'), interval ('every 15m') or one-off ('once at 2025-01-01 09:00')")
    add.add_argument("--id", help="job id (default: derived from the pipeline name)")
    add.add_argument("-p", "--param", dest="params", action="append", default=[], metavar="NAME=VALUE", help="pipeline parameter (repeatable)")
    add.add_argument("--timezone", help="IANA time zone of the schedule (default: settings.timezone)")
    add.add_argument("--catch-up", choices=("skip", "run_once", "run_all"), default="skip", help="what to do with missed fire times")
    add.add_argument("--timeout", type=float, metavar="SECONDS", help="mark runs taking longer as timed out")
    add.add_argument("--executor", choices=("sequential", "threaded"), default="sequential")
    add.add_argument("--tag", dest="tags", action="append", default=[], help="tag (repeatable)")
    add.add_argument("--disabled", action="store_true", help="add the job without enabling it")
    add.add_argument("--replace", action="store_true", help="replace an existing job with the same id")

    listing = group.add("list", help="list jobs with their next fire time", handler=list_jobs, aliases=["ls"])
    listing.add_argument("--tag", help="only jobs with this tag")
    for name, handler, text in (
        ("remove", remove_job, "delete a job"),
        ("enable", enable_job, "enable a job"),
        ("disable", disable_job, "disable a job without deleting it"),
    ):
        group.add(name, help=text, handler=handler, aliases=["rm"] if name == "remove" else []).add_argument("job_id")

    upcoming = group.add("next", help="show the next fire times across all jobs", handler=next_runs)
    upcoming.add_argument("--count", type=positive_int, default=10, help="number of fire times (default: 10)")

    group.add("run-due", help="run every job that is due now, then exit", handler=run_due)
    daemon = group.add("daemon", help="run the scheduler in the foreground", handler=run_daemon)
    daemon.add_argument("--once", action="store_true", help="process one tick, wait for its runs, then exit")
    daemon.add_argument("--max-ticks", type=positive_int, metavar="N", help="stop after N ticks")
    return None


def _job_id(pipeline_path: Path, requested: str | None) -> str:
    return requested or (_SLUG_RE.sub("-", pipeline_path.stem).strip("-") or "pipeline")


def add_job(args: argparse.Namespace, app: "CliApp") -> int:
    from ...pipeline import load_pipeline, parse_param_assignments
    from ...scheduler import Job

    path = app.resolve_pipeline(args.pipeline)
    pipeline = load_pipeline(path)
    params = parse_param_assignments(args.params)
    pipeline.resolve_params(params)
    job_params: dict[str, Any] = {"pipeline": str(path), "params": params, "executor": args.executor}
    if app.config_path is not None:
        job_params["config"] = str(app.config_path)
    job = Job(
        id=_job_id(path, args.id),
        target=PIPELINE_TARGET,
        schedule=args.schedule,
        name=pipeline.name,
        params=job_params,
        enabled=not args.disabled,
        timezone=args.timezone or app.settings.timezone,
        catch_up=args.catch_up,
        timeout=args.timeout,
        tags=tuple(args.tags),
        description=pipeline.description,
    )
    scheduler = _scheduler(app)
    job = scheduler.add_job(job, replace=args.replace)
    next_fire = scheduler.next_fire_time(job.id)
    data = {"job": job.to_dict(), "next_fire": next_fire}
    app.output.emit(data, f"scheduled {job.id}: {job.schedule.describe()}; next run {_when(next_fire)}")
    return ExitCode.OK


def _when(moment: _dt.datetime | None) -> str:
    if moment is None:
        return "never"
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def list_jobs(args: argparse.Namespace, app: "CliApp") -> int:
    scheduler = _scheduler(app)
    rows = scheduler.status()
    if args.tag:
        tagged = {job.id for job in app.job_store().list(tag=args.tag)}
        rows = [row for row in rows if row["id"] in tagged]
    if app.output.json_mode:
        app.output.json(rows)
        return ExitCode.OK
    out = app.output
    table_rows = [
        {
            "id": row["id"],
            "pipeline": row["name"],
            "schedule": row["schedule"],
            "state": out.status("enabled" if row["enabled"] and not row["paused"] else ("paused" if row["paused"] else "disabled")),
            "next run": _when(_dt.datetime.fromisoformat(row["next_fire"])) if row["next_fire"] and row["enabled"] else "-",
            "last": out.status(row["last_status"]) if row["last_status"] else "-",
            "runs": row["runs"],
            "failures": row["failures"],
        }
        for row in rows
    ]
    schema = Schema.of(id="string", pipeline="string", schedule="string", state="string", **{"next run": "string"}, last="string", runs="int", failures="int")
    out.table(Table(schema, table_rows), "text", max_width=50)
    return ExitCode.OK


def remove_job(args: argparse.Namespace, app: "CliApp") -> int:
    _scheduler(app).remove_job(args.job_id)
    app.output.emit({"removed": args.job_id}, f"removed {args.job_id}")
    return ExitCode.OK


def _set_enabled(app: "CliApp", job_id: str, enabled: bool) -> int:
    scheduler = _scheduler(app)
    job = scheduler.update_job(job_id, enabled=enabled)
    next_fire = scheduler.next_fire_time(job_id) if enabled else None
    state = "enabled" if enabled else "disabled"
    detail = f"; next run {_when(next_fire)}" if enabled else ""
    app.output.emit({"job": job.id, "enabled": enabled, "next_fire": next_fire}, f"{state} {job.id}{detail}")
    return ExitCode.OK


def enable_job(args: argparse.Namespace, app: "CliApp") -> int:
    return _set_enabled(app, args.job_id, True)


def disable_job(args: argparse.Namespace, app: "CliApp") -> int:
    return _set_enabled(app, args.job_id, False)


def next_runs(args: argparse.Namespace, app: "CliApp") -> int:
    upcoming = _scheduler(app).upcoming(args.count)
    data = [{"at": moment, "job": job.id, "pipeline": job.name} for moment, job in upcoming]
    if app.output.json_mode:
        app.output.json(data)
        return ExitCode.OK
    if not data:
        app.output.print("no upcoming runs")
        return ExitCode.OK
    rows = [{"at": _when(entry["at"]), "job": entry["job"], "pipeline": entry["pipeline"]} for entry in data]
    app.output.table(Table(Schema.of(at="string", job="string", pipeline="string"), rows), "text", footer=False)
    return ExitCode.OK


def _print_records(app: "CliApp", records: list[Any]) -> int:
    if app.output.json_mode:
        app.output.json([record.to_dict() for record in records])
    elif not records:
        app.output.print("nothing was due")
    else:
        for record in records:
            error = f": {record.error}" if record.error else ""
            app.output.print(f"{record.job_id}: {app.output.status(record.status.value)}{error}")
    return ExitCode.FAILURE if any(record.status.is_failure for record in records) else ExitCode.OK


def run_due(args: argparse.Namespace, app: "CliApp") -> int:
    """Run due jobs synchronously; exit status 1 if any of them failed."""
    scheduler = _scheduler(app, inline=True)
    return _print_records(app, scheduler.tick())


def run_daemon(args: argparse.Namespace, app: "CliApp") -> int:
    from ...scheduler import ThreadPoolRunner

    scheduler = _scheduler(app)
    if args.once:
        records = scheduler.tick()
        if isinstance(scheduler.runner, ThreadPoolRunner):
            scheduler.runner.wait_idle()
        scheduler.stop()
        return _print_records(app, records)
    jobs = len(scheduler.jobs(enabled=True))
    app.output.note(f"scheduler started with {jobs} enabled job(s), store {app.job_store_path} (pid {os.getpid()}); Ctrl-C stops it")
    scheduler.events.subscribe("job.*", lambda event: _log_job_event(app, event))
    try:
        ticks = scheduler.run(max_ticks=args.max_ticks)
    except KeyboardInterrupt:
        app.output.note("stopping: waiting for running jobs to finish")
        ticks = None
    finally:
        scheduler.stop(wait=True)
    if ticks is not None:
        app.output.note(f"scheduler stopped after {ticks} tick(s)")
    return ExitCode.OK


def _log_job_event(app: "CliApp", event: Any) -> None:
    kind = event.kind.split(".", 1)[1]
    if kind in ("started", "finished", "failed", "missed"):
        payload = event.payload
        extra = f": {payload['error']}" if payload.get("error") else (f" ({payload['reason']})" if payload.get("reason") else "")
        app.output.print(f"{_dt.datetime.now().strftime('%H:%M:%S')} {payload.get('job_id')} {app.output.status(kind)}{extra}", err=True)
