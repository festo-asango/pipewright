"""``pipewright run`` and ``pipewright plan``.

``run`` executes a pipeline with live progress, checkpoints every completed
step under ``<home>/runs`` (so ``--resume RUN_ID`` can continue a failed
run), reuses cached step outputs under ``<home>/cache`` and records the run
and its steps in the catalog.  ``plan`` shows what a run would do, as text
or as a Graphviz / Mermaid diagram.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..args import positive_int
from ..errors import ExitCode, UsageError
from ..registry import command

if TYPE_CHECKING:
    from ...pipeline import Pipeline
    from ..app import CliApp

PLAN_FORMATS = ("text", "dot", "mermaid")
