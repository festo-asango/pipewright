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
