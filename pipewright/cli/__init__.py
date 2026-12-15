"""The ``pipewright`` command-line interface.

``pipewright.cli.main.main`` is the console entry point; commands live in
:mod:`pipewright.cli.commands` and register themselves in
:data:`~pipewright.cli.registry.COMMANDS`, where plugins can add their own
with :func:`~pipewright.cli.registry.command`.
"""

from __future__ import annotations

from .app import CliApp
from .errors import ExitCode, UsageError, exit_code_for, format_error
from .main import build_parser, main
from .output import Output, render_table
from .plugins import ENTRY_POINT_GROUP, Plugin, load_plugins
from .registry import COMMANDS, Command, command, subcommands

__all__ = [
    "COMMANDS",
    "CliApp",
    "Command",
    "ENTRY_POINT_GROUP",
    "ExitCode",
    "Output",
    "Plugin",
    "UsageError",
    "build_parser",
    "command",
    "exit_code_for",
    "format_error",
    "load_plugins",
    "main",
    "render_table",
    "subcommands",
]
