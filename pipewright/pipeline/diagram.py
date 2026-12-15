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


def _steps_of(pipeline: Any) -> list[Step]:
    steps = pipeline.steps if hasattr(pipeline, "steps") else pipeline
    return list(steps.values()) if isinstance(steps, Mapping) else list(steps)


def _dot_quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _label(step: Step, show_types: bool) -> str:
    if not show_types:
        return step.id
    return f"{step.id}\n{step.kind.value}: {step.component}"


def to_dot(
    pipeline: Any,
    *,
    statuses: Mapping[str, str] | None = None,
    rankdir: str = "LR",
    title: str | None = None,
    show_types: bool = True,
    reduce: bool = False,
) -> str:
    """Render ``pipeline`` (a Pipeline or an iterable of steps) as Graphviz DOT.

    ``reduce`` drops edges implied by longer paths, which declutters wide
    graphs; named-input edges are always kept.
    """
    steps = _steps_of(pipeline)
    statuses = statuses or {}
    name = title or getattr(pipeline, "name", None) or "pipeline"
    lines = [f"digraph {_dot_quote(name)} {{", f"  rankdir={rankdir};", '  node [fontname="Helvetica", style=filled, fillcolor="#ffffff"];']
    if title or getattr(pipeline, "description", ""):
        lines.append(f"  label={_dot_quote(title or pipeline.description)};")
        lines.append("  labelloc=t;")
    for step in steps:
        attrs = [f"label={_dot_quote(_label(step, show_types))}", f"shape={_DOT_SHAPES[step.kind]}"]
        status = statuses.get(step.id)
        if status in _STATUS_COLORS:
            attrs.append(f'fillcolor="{_STATUS_COLORS[status]}"')
        if not step.enabled or status == "skipped":
            attrs.append("style=\"filled,dashed\"")
        if step.tags:
            attrs.append(f"tooltip={_dot_quote('tags: ' + ', '.join(step.tags))}")
        lines.append(f"  {_dot_quote(step.id)} [{', '.join(attrs)}];")
    kept = _edges(steps, reduce)
    for step in steps:
        for item in step.inputs:
            if (item.step, step.id) not in kept and not item.name:
                continue
            attrs = f" [label={_dot_quote(item.name)}]" if item.name else ""
            lines.append(f"  {_dot_quote(item.step)} -> {_dot_quote(step.id)}{attrs};")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _edges(steps: Iterable[Step], reduce: bool) -> set[tuple[str, str]]:
    dag = DAG.from_steps(steps, strict=False)
    if reduce:
        dag = dag.transitive_reduction()
    return set(dag.edges)
