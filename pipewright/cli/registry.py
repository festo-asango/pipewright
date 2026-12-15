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


def _sentence(text: str) -> str:
    text = text.strip()
    if not text:
        return text
    return text[0].upper() + text[1:] + ("" if text.endswith(".") else ".")


def add_global_options(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    """Add the options every command accepts.

    With ``suppress`` the options get :data:`argparse.SUPPRESS` defaults, so a
    subcommand parser only sets them when they are given after the
    subcommand and never overwrites values given before it.
    """
    default = argparse.SUPPRESS if suppress else None
    group = parser.add_argument_group("global options")
    group.add_argument("--config", metavar="FILE", default=default, help="settings file (default: pipewright.toml of the project)")
    group.add_argument("--log-level", choices=LOG_LEVELS, type=str.upper, default=default, help="logging threshold")
    group.add_argument("--log-format", choices=LOG_FORMATS, default=default, help="log line format")
    group.add_argument("--json", action="store_true", default=argparse.SUPPRESS if suppress else False, help="machine-readable JSON output")
    group.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS if suppress else False, help="disable coloured output")


@functools.lru_cache(maxsize=1)
def global_parent() -> argparse.ArgumentParser:
    """Parent parser carrying the global options with suppressed defaults."""
    parent = argparse.ArgumentParser(add_help=False)
    add_global_options(parent, suppress=True)
    return parent


class HelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Keeps descriptions as written and widens the option column a little."""

    def __init__(self, prog: str) -> None:
        super().__init__(prog, max_help_position=32)


class CommandGroup:
    """Adds subcommands that inherit the global options."""

    def __init__(self, action: Any) -> None:
        self._action = action

    def add(
        self,
        name: str,
        *,
        help: str,
        handler: Handler | None = None,
        aliases: Sequence[str] = (),
        description: str = "",
    ) -> argparse.ArgumentParser:
        parser = self._action.add_parser(
            name,
            help=help,
            aliases=list(aliases),
            description=description or _sentence(help),
            parents=[global_parent()],
            formatter_class=HelpFormatter,
        )
        if handler is not None:
            parser.set_defaults(handler=handler)
        return parser


def subcommands(parser: argparse.ArgumentParser, *, dest: str, title: str = "commands", required: bool = False) -> CommandGroup:
    """Create a subcommand group on ``parser``.

    Unless ``required`` is set, running the parent without a subcommand
    prints its help and exits with the usage status.
    """
    action = parser.add_subparsers(dest=dest, title=title, metavar="COMMAND")
    action.required = required
    parser.set_defaults(handler=functools.partial(_print_help, parser))
    return CommandGroup(action)


def _print_help(parser: argparse.ArgumentParser, args: argparse.Namespace, app: "CliApp") -> int:
    parser.print_help(app.output.stdout)
    return 2


def ordered_commands() -> list[Command]:
    """Registered commands in help order."""
    return sorted((COMMANDS.get(name) for name in COMMANDS.names()), key=lambda c: (c.order, c.name))


def install_commands(parser: argparse.ArgumentParser) -> None:
    """Add every registered command to the top-level ``parser``."""
    group = subcommands(parser, dest="command")
    for entry in ordered_commands():
        sub = group.add(entry.name, help=entry.help, aliases=entry.aliases, description=entry.description)
        handler = entry.configure(sub)
        if handler is not None:
            sub.set_defaults(handler=handler)
