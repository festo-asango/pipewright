"""Text diagrams of pipelines: Graphviz DOT and Mermaid flowcharts.

Both renderers draw one node per step, shaped by kind, labelled with the
step id and component type, and an edge per input (named inputs label their
edge).  An optional ``statuses`` mapping (step id to ``succeeded``,
``failed``, ``skipped`` ...) colours nodes, which lets run reports show
where a run stopped.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from .dag import DAG
from .step import Step, StepKind

_DOT_SHAPES = {
    StepKind.SOURCE: "cylinder",
    StepKind.TRANSFORM: "box",
    StepKind.SINK: "folder",
    StepKind.VALIDATE: "diamond",
    StepKind.CUSTOM: "component",
}

_STATUS_COLORS = {
    "succeeded": "#c8e6c9",
    "cached": "#bbdefb",
    "failed": "#ffcdd2",
    "skipped": "#eeeeee",
    "cancelled": "#ffe0b2",
    "running": "#fff9c4",
    "pending": "#ffffff",
}

_MERMAID_SHAPES = {
    StepKind.SOURCE: ("[(", ")]"),
    StepKind.TRANSFORM: ("[", "]"),
    StepKind.SINK: ("[/", "/]"),
    StepKind.VALIDATE: ("{", "}"),
    StepKind.CUSTOM: ("[[", "]]"),
}

_MERMAID_ID_RE = re.compile(r"[^A-Za-z0-9_]")
