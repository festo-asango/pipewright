"""The ``pipewright`` entry point.

:func:`main` runs in three phases:

1. the global options (``--config``, ``--log-level``, ``--json``...) are read
   from the command line on their own, because they decide which settings
   file and which plugins are used;
2. settings are loaded, logging configured and plugins imported, after
   which the full parser (built-in commands, the optional ``serve`` command
   and plugin commands) is built and the command line parsed;
3. the selected handler runs; its return value is the exit status, and any
   exception is rendered by :mod:`pipewright.cli.errors` and mapped to a
   documented exit status instead of a traceback.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import sys
import traceback
from typing import Iterator, Sequence

from .. import __version__
from ..core.errors import PipewrightError
from . import commands
from .app import CliApp
from .errors import ExitCode, error_payload, exit_code_for, format_error
from .output import Output, dumps_json
from .plugins import load_plugins
from .registry import HelpFormatter, add_global_options, install_commands

log = logging.getLogger("pipewright.cli")

DESCRIPTION = """\
Build, validate, query and schedule data pipelines.

Run `pipewright init` to create a project with an example pipeline, then
`pipewright run example`.  `pipewright COMMAND --help` describes a command.
"""

EPILOG = """\
exit status: 0 ok, 1 check failed, 2 usage, 3 configuration, 4 not found,
5 data, 6 expression or SQL, 7 pipeline, 8 catalog or scheduler, 70 internal
error, 130 interrupted
"""


class _PreParseError(Exception):
    """Raised instead of exiting when the global options cannot be read on their own."""


class _GlobalOptionParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _PreParseError(message)


def _global_options(argv: list[str]) -> argparse.Namespace:
    """The global options in ``argv``; on errors the defaults (the full parse reports them)."""
    parser = _GlobalOptionParser(add_help=False, allow_abbrev=False)
    add_global_options(parser, suppress=False)
    try:
        return parser.parse_known_args(argv)[0]
    except _PreParseError:
        return parser.parse_known_args([])[0]


def build_parser() -> argparse.ArgumentParser:
    """The complete parser with every registered command."""
    commands.load_optional_commands()
    parser = argparse.ArgumentParser(
        prog="pipewright",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=HelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"pipewright {__version__}")
    add_global_options(parser, suppress=False)
    install_commands(parser)
    return parser


def _report(output: Output, exc: BaseException, *, verbose: bool) -> int:
    code = exit_code_for(exc)
    if output.json_mode:
        output.print(dumps_json(error_payload(exc)), err=True)
    else:
        output.print(format_error(exc, color=output.error_color, verbose=verbose), err=True)
        if verbose and code is ExitCode.INTERNAL:
            output.print("".join(traceback.format_exception(exc)).rstrip("\n"), err=True)
    return int(code)


def _parse(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace | int:
    """Parse ``argv``; ``--help``, ``--version`` and usage errors return their exit status."""
    try:
        return parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else ExitCode.USAGE


@contextlib.contextmanager
def _scoped_logging() -> Iterator[None]:
    """Restore the ``pipewright`` logger afterwards, for callers running :func:`main` in-process."""
    logger = logging.getLogger("pipewright")
    handlers, level, propagate = list(logger.handlers), logger.level, logger.propagate
    try:
        yield
    finally:
        for handler in list(logger.handlers):
            if handler not in handlers:
                logger.removeHandler(handler)
        for handler in handlers:
            if handler not in logger.handlers:
                logger.addHandler(handler)
        logger.setLevel(level)
        logger.propagate = propagate


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line ``argv`` (default: ``sys.argv[1:]``) and return the exit status."""
    with _scoped_logging():
        return _main(list(sys.argv[1:] if argv is None else argv))


def _main(args_list: list[str]) -> int:
    known = _global_options(args_list)
    fallback = Output(json_mode=bool(known.json), color=False if known.no_color else None)
    try:
        app = CliApp.create(
            config=known.config,
            json_mode=bool(known.json),
            no_color=bool(known.no_color),
            log_level=known.log_level,
            log_format=known.log_format,
        )
    except PipewrightError as exc:
        return _report(fallback, exc, verbose=False)
    try:
        app.configure_logging()
        load_plugins(app.settings.plugin_paths, base_dir=app.project_dir, use_entry_points=not os.environ.get("PIPEWRIGHT_NO_PLUGINS"))
        parser = build_parser()
        app.parser = parser
        parsed = _parse(parser, args_list)
        if isinstance(parsed, int):
            return parsed
        handler = getattr(parsed, "handler", None)
        if handler is None:
            parser.print_help(app.output.stdout)
            return ExitCode.USAGE
        log.debug("running %s", " ".join(args_list))
        return int(handler(parsed, app) or ExitCode.OK)
    except BrokenPipeError:
        # The reader went away (``pipewright head x | head -1``); stop quietly.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return ExitCode.OK
    except (Exception, KeyboardInterrupt) as exc:
        # Library errors get their documented status; anything else is an internal error (70).
        return _report(app.output, exc, verbose=app.verbose)
    finally:
        app.close()
