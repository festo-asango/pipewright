"""Choosing a subset of steps to run.

Selectors follow a small syntax:

``clean``
    the step with that id (``*`` and ``?`` wildcards are allowed);
``+clean``
    the step and everything upstream of it;
``clean+``
    the step and everything downstream of it;
``+clean+``
    both directions;
``tag:nightly`` / ``kind:sink`` / ``type:csv``
    every step with that tag, kind or component type (combinable with ``+``).

A selection is the union of its ``include`` selectors (all steps when there
are none) minus the union of its ``exclude`` selectors.
"""

from __future__ import annotations

import dataclasses
import fnmatch
from typing import Iterable, Mapping

from ..core.errors import ConfigError, PipelineError, suggest
from .dag import DAG
from .step import Step

SELECTOR_METHODS = ("id", "tag", "kind", "type")


@dataclasses.dataclass(frozen=True)
class Selector:
    """One parsed selector expression."""

    text: str
    method: str
    value: str
    upstream: bool = False
    downstream: bool = False

    @classmethod
    def parse(cls, text: str) -> "Selector":
        raw = text.strip()
        if not raw:
            raise ConfigError("empty step selector")
        body = raw
        upstream = body.startswith("+")
        if upstream:
            body = body[1:]
        downstream = body.endswith("+")
        if downstream:
            body = body[:-1]
        method, sep, value = body.partition(":")
        if not sep:
            method, value = "id", body
        method = method.strip().lower()
        value = value.strip()
        if method not in SELECTOR_METHODS:
            hint = suggest(method, SELECTOR_METHODS)
            message = f"unknown selector method {method!r} in {raw!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise ConfigError(message, details={"selector": raw})
        if not value:
            raise ConfigError(f"selector {raw!r} has no value", details={"selector": raw})
        return cls(raw, method, value, upstream, downstream)

    @property
    def is_pattern(self) -> bool:
        return any(ch in self.value for ch in "*?[")

    def matches(self, step: Step) -> bool:
        """Whether ``step`` is matched before graph expansion."""
        if self.method == "id":
            return fnmatch.fnmatchcase(step.id, self.value)
        if self.method == "tag":
            return any(fnmatch.fnmatchcase(tag, self.value) for tag in step.tags)
        if self.method == "kind":
            return step.kind.value == self.value.lower()
        return fnmatch.fnmatchcase(step.type.lower(), self.value.lower())

    def resolve(self, steps: Mapping[str, Step], dag: DAG) -> set[str]:
        """Step ids matched by this selector, including graph expansion."""
        matched = {sid for sid, step in steps.items() if self.matches(step)}
        if not matched and self.method == "id" and not self.is_pattern:
            hint = suggest(self.value, steps)
            message = f"selector {self.text!r} matches no step"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise PipelineError(message, details={"selector": self.text})
        result = set(matched)
        if self.upstream:
            result |= dag.ancestors(matched)
        if self.downstream:
            result |= dag.descendants(matched)
        return result


def parse_selectors(value: str | Iterable[str] | None) -> list[Selector]:
    """Parse selectors given as a list or a whitespace/comma separated string."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    return [item if isinstance(item, Selector) else Selector.parse(item) for item in value]


@dataclasses.dataclass(frozen=True)
class Selection:
    """Result of applying selectors: chosen steps in execution order."""

    selected: tuple[str, ...]
    excluded: tuple[str, ...]
    include: tuple[Selector, ...] = ()
    exclude: tuple[Selector, ...] = ()

    @property
    def is_complete(self) -> bool:
        """True when nothing was filtered out."""
        return not self.include and not self.excluded

    def __contains__(self, step_id: object) -> bool:
        return step_id in self.selected


def select_steps(
    steps: Mapping[str, Step] | Iterable[Step],
    dag: DAG | None = None,
    include: str | Iterable[str] | None = None,
    exclude: str | Iterable[str] | None = None,
) -> Selection:
    """Apply ``include``/``exclude`` selectors to ``steps``."""
    by_id = dict(steps) if isinstance(steps, Mapping) else {s.id: s for s in steps}
    graph = dag if dag is not None else DAG.from_steps(by_id.values(), strict=False)
    includes = parse_selectors(include)
    excludes = parse_selectors(exclude)
    if includes:
        chosen: set[str] = set()
        for selector in includes:
            chosen |= selector.resolve(by_id, graph)
    else:
        chosen = set(by_id)
    removed: set[str] = set()
    for selector in excludes:
        removed |= selector.resolve(by_id, graph) & chosen
    order = [sid for sid in graph.topological_order() if sid in by_id]
    selected = tuple(sid for sid in order if sid in chosen and sid not in removed)
    excluded = tuple(sid for sid in order if sid not in selected)
    return Selection(selected, excluded, tuple(includes), tuple(excludes))


def missing_inputs(selection: Iterable[str], dag: DAG, available: Iterable[str] = ()) -> dict[str, list[str]]:
    """For each selected step, the upstream steps that are neither selected nor available."""
    chosen = set(selection)
    present = chosen | set(available)
    missing: dict[str, list[str]] = {}
    for sid in chosen:
        gaps = [u for u in dag.upstream(sid) if u not in present]
        if gaps:
            missing[sid] = gaps
    return missing
