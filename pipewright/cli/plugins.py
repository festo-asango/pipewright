"""Loading plugins: extra components and commands from other packages.

Plugins come from two places:

* ``settings.plugin_paths``: dotted module names (``acme.pipewright_ext``),
  Python files (``plugins/geo.py``) or package directories, relative paths
  being resolved against the project directory;
* installed distributions advertising an entry point in the
  ``pipewright.plugins`` group.

Importing a plugin module registers its sources, sinks, transforms, rules
or functions in the core registries.  A module may also define
``register_cli(commands)``, called once with
:data:`pipewright.cli.registry.COMMANDS` so it can add subcommands with
:func:`pipewright.cli.registry.command`.  An entry point may name a module or
a callable; a callable is invoked without arguments.

Every failure is reported as a :class:`~pipewright.core.errors.PluginError`
naming the plugin and where it came from.
"""

from __future__ import annotations

import dataclasses
import importlib
import importlib.metadata
import importlib.util
import logging
import sys
import threading
import types
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..core.errors import PipewrightError, PluginError
from .registry import COMMANDS

log = logging.getLogger("pipewright.cli.plugins")

ENTRY_POINT_GROUP = "pipewright.plugins"
CLI_HOOK = "register_cli"

_lock = threading.Lock()
_activated: dict[str, "Plugin"] = {}


@dataclasses.dataclass(frozen=True)
class Plugin:
    """A plugin that was loaded into this process."""

    name: str
    origin: str
    module: str
    commands: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "origin": self.origin, "module": self.module, "commands": list(self.commands)}


def _is_path(spec: str) -> bool:
    return spec.endswith(".py") or "/" in spec or "\\" in spec or spec.startswith(".")


def _import_file(path: Path) -> types.ModuleType:
    """Import a single Python file under a module name derived from its stem."""
    module_name = f"pipewright_plugin_{path.stem.replace('-', '_')}"
    existing = sys.modules.get(module_name)
    if existing is not None and getattr(existing, "__file__", None) == str(path):
        return existing
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise PluginError(f"cannot import plugin file {path}", details={"plugin": str(path)})
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module
