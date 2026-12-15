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
