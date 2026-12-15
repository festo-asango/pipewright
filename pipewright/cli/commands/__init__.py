"""Built-in ``pipewright`` subcommands.

Importing this package registers every built-in command in
:data:`pipewright.cli.registry.COMMANDS`.  Command modules import the data
packages (``pipewright.io``, ``pipewright.validate``...) inside their
handlers, so building the parser for ``--help`` or completion stays fast.

Commands that live in other packages are listed in
:data:`OPTIONAL_COMMAND_MODULES` and loaded when those packages are
installed, the same way :func:`pipewright.pipeline.load_builtin_components`
treats optional component packages.
"""

from __future__ import annotations

import importlib
import logging

from . import catalog, completion, components, data, project, quality, query, run, schedule

log = logging.getLogger("pipewright.cli")

#: Modules outside this package that register commands when imported.
OPTIONAL_COMMAND_MODULES = ("pipewright.server.command",)

BUILTIN_MODULES = (catalog, completion, components, data, project, quality, query, run, schedule)


def load_optional_commands() -> list[str]:
    """Import :data:`OPTIONAL_COMMAND_MODULES`; returns the modules that loaded.

    A module that is not installed is skipped; an import error raised from
    inside an installed module propagates, since hiding it would make the
    command disappear without explanation.
    """
    loaded = []
    for module in OPTIONAL_COMMAND_MODULES:
        try:
            importlib.import_module(module)
        except ModuleNotFoundError as exc:
            if exc.name is None or not module.startswith(exc.name):
                raise
            log.debug("optional command module %s is not installed", module)
            continue
        loaded.append(module)
    return loaded


__all__ = ["BUILTIN_MODULES", "OPTIONAL_COMMAND_MODULES", "load_optional_commands"]
