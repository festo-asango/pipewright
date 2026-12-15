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
