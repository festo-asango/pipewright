"""Structural comparison of two versions of a pipeline.

:func:`diff_pipelines` reports added, removed and changed steps together
with parameter and settings changes.  Step options are compared after
layering kind defaults (:meth:`Pipeline.effective_options`), so editing a
``[defaults.source]`` table shows up on every source it affects.

:meth:`PipelineDiff.affected` answers "what must be re-run after this
edit?": added steps, steps whose output-relevant fields changed, and
everything downstream of them in the new version.  Changes to tags,
descriptions, retry policies or timeouts do not alter a step's output and
are reported but not counted as affecting it.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Iterable

from .model import Pipeline
from .step import Step, function_identity

#: Step fields whose changes cannot alter the step's output.
COSMETIC_FIELDS = frozenset({"tags", "description", "retry", "timeout", "cache"})


@dataclasses.dataclass(frozen=True)
class FieldChange:
    """One differing field; ``field`` is dotted for options (``options.where``)."""

    field: str
    old: Any
    new: Any

    @property
    def cosmetic(self) -> bool:
        return self.field in COSMETIC_FIELDS

    def describe(self) -> str:
        return f"{self.field}: {_show(self.old)} -> {_show(self.new)}"


@dataclasses.dataclass(frozen=True)
class StepChange:
    """All differing fields of a step present in both versions."""

    step: str
    changes: tuple[FieldChange, ...]

    @property
    def fields(self) -> list[str]:
        return [c.field for c in self.changes]

    @property
    def cosmetic(self) -> bool:
        """True when no change can alter the step's output."""
        return all(c.cosmetic for c in self.changes)


@dataclasses.dataclass
class PipelineDiff:
    """Differences between an ``old`` and a ``new`` pipeline."""

    old: Pipeline
    new: Pipeline
    added: list[str] = dataclasses.field(default_factory=list)
    removed: list[str] = dataclasses.field(default_factory=list)
    changed: dict[str, StepChange] = dataclasses.field(default_factory=dict)
    params: list[FieldChange] = dataclasses.field(default_factory=list)
    settings: list[FieldChange] = dataclasses.field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.changed or self.params or self.settings)

    def affected(self) -> list[str]:
        """Steps of the new version to re-run, in topological order."""
        roots = set(self.added) | {s for s, c in self.changed.items() if not c.cosmetic}
        dag = self.new.dag(strict=False)
        return dag.ordered(dag.with_downstream(roots)) if roots else []

    def to_dict(self) -> dict[str, Any]:
        return {
            "added": list(self.added),
            "removed": list(self.removed),
            "changed": {s: [dataclasses.asdict(c) for c in ch.changes] for s, ch in self.changed.items()},
            "params": [dataclasses.asdict(c) for c in self.params],
            "settings": [dataclasses.asdict(c) for c in self.settings],
            "affected": self.affected(),
        }

    def format(self) -> str:
        """Readable multi-line report (``no changes`` when identical)."""
        if self.empty:
            return f"pipeline {self.new.name!r}: no changes"
        lines = [f"pipeline {self.old.name!r} -> {self.new.name!r}"]
        lines += [f"  + {self.new.get(s).label}" for s in self.added]
        lines += [f"  - {self.old.get(s).label}" for s in self.removed]
        for step_id, change in self.changed.items():
            note = " (no effect on output)" if change.cosmetic else ""
            lines.append(f"  ~ {step_id}{note}")
            lines += [f"      {c.describe()}" for c in change.changes]
        lines += [f"  param {c.describe()}" for c in self.params]
        lines += [f"  setting {c.describe()}" for c in self.settings]
        affected = self.affected()
        if affected:
            lines.append(f"  re-run: {', '.join(affected)}")
        return "\n".join(lines)


def diff_pipelines(old: Pipeline, new: Pipeline) -> PipelineDiff:
    """Compare two pipelines step by step (steps are matched by id)."""
    old_ids, new_ids = set(old.step_ids), set(new.step_ids)
    diff = PipelineDiff(
        old,
        new,
        added=[s for s in new.step_ids if s not in old_ids],
        removed=[s for s in old.step_ids if s not in new_ids],
    )
    for step_id in new.step_ids:
        if step_id in old_ids:
            changes = diff_steps(old.get(step_id), new.get(step_id), old, new)
            if changes:
                diff.changed[step_id] = StepChange(step_id, tuple(changes))
    diff.params = _diff_mappings(
        {n: spec.to_dict() for n, spec in old.params.items()},
        {n: spec.to_dict() for n, spec in new.params.items()},
    )
    diff.settings = _diff_mappings(old.settings.to_dict(), new.settings.to_dict())
    return diff


def diff_steps(old: Step, new: Step, old_pipeline: Pipeline | None = None, new_pipeline: Pipeline | None = None) -> list[FieldChange]:
    """Field-level differences between two versions of one step.

    With the owning pipelines given, options are compared with kind
    defaults applied.
    """
    changes: list[FieldChange] = []
    for name, old_value, new_value in _step_fields(old, new):
        if old_value != new_value:
            changes.append(FieldChange(name, old_value, new_value))
    old_options = old_pipeline.effective_options(old) if old_pipeline else dict(old.options)
    new_options = new_pipeline.effective_options(new) if new_pipeline else dict(new.options)
    changes += _diff_mappings(old_options, new_options, prefix="options.")
    return changes


def _step_fields(old: Step, new: Step) -> Iterable[tuple[str, Any, Any]]:
    yield "kind", old.kind.value, new.kind.value
    yield "type", old.component, new.component
    yield "inputs", [str(i) for i in old.inputs], [str(i) for i in new.inputs]
    yield "condition", old.condition, new.condition
    yield "enabled", old.enabled, new.enabled
    yield "function", _function(old), _function(new)
    yield "retry", old.retry.to_dict() if old.retry else None, new.retry.to_dict() if new.retry else None
    yield "timeout", old.timeout, new.timeout
    yield "cache", old.cache, new.cache
    yield "tags", sorted(old.tags), sorted(new.tags)
    yield "description", old.description, new.description


def _function(step: Step) -> str | None:
    return function_identity(step.function) if step.function is not None else None


def _diff_mappings(old: dict[str, Any], new: dict[str, Any], *, prefix: str = "") -> list[FieldChange]:
    keys = list(old) + [k for k in new if k not in old]
    return [FieldChange(prefix + k, old.get(k), new.get(k)) for k in keys if old.get(k) != new.get(k)]


def _show(value: Any, limit: int = 60) -> str:
    text = "(unset)" if value is None else repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."
