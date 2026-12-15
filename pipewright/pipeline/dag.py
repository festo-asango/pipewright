"""Directed acyclic graphs of step dependencies.

:class:`DAG` stores nodes in insertion order and keeps both upstream and
downstream adjacency so that ancestor/descendant queries, topological
ordering and level computation are linear in the size of the graph.  All
orderings are deterministic: ties are broken by insertion order.
"""

from __future__ import annotations

import heapq
from typing import Any, Iterable, Iterator, Mapping

from ..core.errors import CycleError, PipelineError, suggest
from .step import Step


class DAG:
    """A dependency graph whose edges point from upstream to downstream."""

    def __init__(self, nodes: Iterable[str] = (), edges: Iterable[tuple[str, str]] = ()) -> None:
        self._index: dict[str, int] = {}
        self._up: dict[str, list[str]] = {}
        self._down: dict[str, list[str]] = {}
        for node in nodes:
            self.add_node(node)
        for upstream, downstream in edges:
            self.add_edge(upstream, downstream)

    # -- construction -------------------------------------------------------

    @classmethod
    def from_dependencies(cls, dependencies: Mapping[str, Iterable[str]], *, strict: bool = True) -> "DAG":
        """Build from ``{node: [upstream, ...]}``.

        With ``strict`` an upstream name that is not itself a key raises
        :class:`PipelineError`; otherwise it is added as a node.
        """
        dag = cls(dependencies)
        for node, upstreams in dependencies.items():
            for upstream in upstreams:
                if upstream not in dag:
                    if strict:
                        hint = suggest(upstream, dependencies)
                        message = f"step {node!r} depends on unknown step {upstream!r}"
                        if hint:
                            message += f"; did you mean {hint!r}?"
                        raise PipelineError(message, details={"step": node, "input": upstream})
                    dag.add_node(upstream)
                dag.add_edge(upstream, node)
        return dag

    @classmethod
    def from_steps(cls, steps: Iterable[Step], *, strict: bool = True) -> "DAG":
        return cls.from_dependencies({step.id: step.input_ids for step in steps}, strict=strict)

    @classmethod
    def from_pipeline(cls, pipeline: Any, *, strict: bool = True) -> "DAG":
        """Graph of a :class:`~pipewright.pipeline.model.Pipeline` (or anything with ``steps``)."""
        return cls.from_steps(pipeline.steps, strict=strict)

    def add_node(self, node: str) -> None:
        if node not in self._index:
            self._index[node] = len(self._index)
            self._up[node] = []
            self._down[node] = []

    def add_edge(self, upstream: str, downstream: str) -> None:
        if upstream == downstream:
            raise CycleError([upstream, upstream])
        self.add_node(upstream)
        self.add_node(downstream)
        if upstream not in self._up[downstream]:
            self._up[downstream].append(upstream)
            self._down[upstream].append(downstream)

    def remove_node(self, node: str) -> None:
        self._require(node)
        for upstream in self._up.pop(node):
            self._down[upstream].remove(node)
        for downstream in self._down.pop(node):
            self._up[downstream].remove(node)
        del self._index[node]
