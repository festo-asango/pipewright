"""The command registry and argparse plumbing shared by every subcommand.

Commands register themselves with the :func:`command` decorator.  The
decorated function receives the subcommand's
:class:`argparse.ArgumentParser`, adds its arguments and returns the
handler that runs it (or registers nested subcommands through
:func:`subcommands` and returns ``None``)::

    @command("head", help="print the first rows of a dataset")
    def head_command(parser):
        parser.add_argument("data")
        return run_head

    def run_head(args, app) -> int: ...

Plugins add commands the same way (see :mod:`pipewright.cli.plugins`).
Global options are accepted before and after the subcommand name:
``pipewright --json head x.csv`` and ``pipewright head x.csv --json`` are
equivalent.
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
from typing import TYPE_CHECKING, Any, Callable, Sequence

from ..core.registry import Registry

if TYPE_CHECKING:
    from .app import CliApp

Handler = Callable[[argparse.Namespace, "CliApp"], "int | None"]
Configure = Callable[[argparse.ArgumentParser], "Handler | None"]

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_FORMATS = ("text", "json")


@dataclasses.dataclass(frozen=True)
class Command:
    """A top-level ``pipewright`` subcommand."""

    name: str
    configure: Configure
    help: str = ""
    description: str = ""
    aliases: tuple[str, ...] = ()
    #: Position in ``--help`` (lower first); ties are ordered by name.
    order: int = 100


#: Every registered subcommand, keyed by name.
COMMANDS: Registry[Command] = Registry("command")


def command(
    name: str,
    *,
    help: str,
    description: str = "",
    aliases: Sequence[str] = (),
    order: int = 100,
    replace: bool = False,
) -> Callable[[Configure], Configure]:
    """Register the decorated configure function as subcommand ``name``."""

    def decorator(configure: Configure) -> Configure:
        entry = Command(name, configure, help=help, description=description or _sentence(help), aliases=tuple(aliases), order=order)
        COMMANDS.add(name, entry, replace=replace)
        return configure

    return decorator
