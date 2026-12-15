"""``pipewright components``: what can be used in pipelines, rules and expressions.

Registries may declare entries lazily (name plus defining module), so the
default listing only reads names, aliases and module paths and imports
nothing.  ``--details`` or naming a single component imports the defining
modules to show descriptions and configuration options.
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import logging
from typing import TYPE_CHECKING, Any

from ...core.errors import NotFoundError
from ...core.registry import ALL_REGISTRIES, Registry
from ...core.schema import Schema
from ...core.table import Table
from ..errors import ExitCode
from ..registry import command

if TYPE_CHECKING:
    from ..app import CliApp

log = logging.getLogger("pipewright.cli")

#: Packages whose import declares the built-in components of each kind.
COMPONENT_PACKAGES = ("pipewright.io", "pipewright.transforms", "pipewright.validate", "pipewright.sql", "pipewright.report", "pipewright.expr")
_PLURALS = {f"{kind}s": kind for kind in ALL_REGISTRIES}
