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
