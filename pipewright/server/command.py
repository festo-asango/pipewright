"""``pipewright serve``: the HTTP API and dashboard for a project.

::

    pipewright serve                         # http://127.0.0.1:8750
    pipewright serve --host 0.0.0.0 --port 9000 --token "$PIPEWRIGHT_TOKEN"
    pipewright serve --cors https://tools.example.org

The command registers itself in the CLI command registry when this module is
imported; the CLI imports it when the server package is installed.
"""

from __future__ import annotations

import argparse
import os
from typing import TYPE_CHECKING, Any

from ..cli.args import positive_int
from ..cli.errors import ExitCode, UsageError
from ..cli.registry import command

if TYPE_CHECKING:
    from ..cli.app import CliApp

TOKEN_ENV = "PIPEWRIGHT_TOKEN"


@command("serve", help="serve the HTTP API and the dashboard", order=80)
def serve_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("--host", default="127.0.0.1", help="interface to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8750, help="TCP port (default: 8750; 0 picks a free port)")
    parser.add_argument("--token", help=f"require this bearer token (default: ${TOKEN_ENV} when set)")
    parser.add_argument("--pipelines", metavar="DIR", help="directory of pipeline files (default: the project's pipelines directory)")
    parser.add_argument("--cors", dest="cors_origins", action="append", default=[], metavar="ORIGIN", help="allow browser requests from ORIGIN ('*' for any; repeatable)")
    parser.add_argument("--max-runs", type=positive_int, default=4, metavar="N", help="pipeline runs executed at the same time (default: 4)")
    parser.add_argument("--title", default="pipewright", help="dashboard title")
    return run_serve


def run_serve(args: argparse.Namespace, app: "CliApp") -> int:
    from .service import create_app, serve

    if not 0 <= args.port <= 65535:
        raise UsageError(f"port must be between 0 and 65535, got {args.port}", details={"port": args.port})
    token = args.token or os.environ.get(TOKEN_ENV) or None
    if args.host not in ("127.0.0.1", "localhost", "::1") and token is None:
        app.output.warn(f"serving on {args.host} without a token; set --token or ${TOKEN_ENV} to require one")
    service = create_app(
        app.settings,
        catalog=app.catalog,
        pipelines_dir=args.pipelines or app.pipelines_dir,
        jobs_path=app.job_store_path,
        token=token,
        cors_origins=args.cors_origins,
        max_concurrent_runs=args.max_runs,
        title=args.title,
    )

    def ready(url: str) -> None:
        app.output.emit({"url": url, "auth": token is not None}, f"serving {url} (press Ctrl+C to stop)")

    try:
        serve(args.host, args.port, app=service, ready=ready)
    except KeyboardInterrupt:
        app.output.note("stopped")
    return ExitCode.OK
