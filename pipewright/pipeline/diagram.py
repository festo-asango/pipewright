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


def mermaid_id(step_id: str) -> str:
    """Mermaid node ids may only contain word characters."""
    cleaned = _MERMAID_ID_RE.sub("_", step_id)
    return cleaned if cleaned[:1].isalpha() else f"s_{cleaned}"


def _mermaid_text(text: str) -> str:
    return '"' + text.replace('"', "#quot;") + '"'


def to_mermaid(
    pipeline: Any,
    *,
    statuses: Mapping[str, str] | None = None,
    direction: str = "LR",
    show_types: bool = True,
    reduce: bool = False,
) -> str:
    """Render ``pipeline`` as a Mermaid ``flowchart`` definition."""
    steps = _steps_of(pipeline)
    statuses = statuses or {}
    lines = [f"flowchart {direction}"]
    for step in steps:
        left, right = _MERMAID_SHAPES[step.kind]
        label = _label(step, show_types).replace("\n", "<br/>")
        lines.append(f"  {mermaid_id(step.id)}{left}{_mermaid_text(label)}{right}")
    kept = _edges(steps, reduce)
    for step in steps:
        for item in step.inputs:
            if (item.step, step.id) not in kept and not item.name:
                continue
            arrow = f"-- {_mermaid_text(item.name)} -->" if item.name else "-->"
            lines.append(f"  {mermaid_id(item.step)} {arrow} {mermaid_id(step.id)}")
    used = sorted({statuses[s.id] for s in steps if statuses.get(s.id) in _STATUS_COLORS})
    for status in used:
        lines.append(f"  classDef {status} fill:{_STATUS_COLORS[status]}")
        members = ",".join(mermaid_id(s.id) for s in steps if statuses.get(s.id) == status)
        lines.append(f"  class {members} {status}")
    disabled = [mermaid_id(s.id) for s in steps if not s.enabled]
    if disabled:
        lines.append("  classDef disabled stroke-dasharray: 5 5")
        lines.append(f"  class {','.join(disabled)} disabled")
    return "\n".join(lines) + "\n"


def to_text(pipeline: Any, *, statuses: Mapping[str, str] | None = None) -> str:
    """Plain-text rendering grouped by parallel level, for terminals and logs."""
    steps = {s.id: s for s in _steps_of(pipeline)}
    statuses = statuses or {}
    dag = DAG.from_steps(steps.values(), strict=False)
    lines: list[str] = []
    for number, level in enumerate(dag.levels(), start=1):
        lines.append(f"level {number}:")
        for sid in level:
            step = steps.get(sid)
            if step is None:
                lines.append(f"  {sid} (missing)")
                continue
            status = f" [{statuses[sid]}]" if sid in statuses else ""
            inputs = f" <- {', '.join(str(i) for i in step.inputs)}" if step.inputs else ""
            lines.append(f"  {step.label}{inputs}{status}")
    return "\n".join(lines)
