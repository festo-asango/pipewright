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

    def copy(self) -> "DAG":
        return DAG(self.nodes, self.edges)

    # -- basic queries ------------------------------------------------------

    def _require(self, node: str) -> None:
        if node not in self._index:
            hint = suggest(node, self._index)
            message = f"unknown step {node!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise PipelineError(message, details={"step": node})

    @property
    def nodes(self) -> list[str]:
        return list(self._index)

    @property
    def edges(self) -> list[tuple[str, str]]:
        return [(up, node) for node in self._index for up in self._up[node]]

    def __contains__(self, node: object) -> bool:
        return node in self._index

    def __iter__(self) -> Iterator[str]:
        return iter(self._index)

    def __len__(self) -> int:
        return len(self._index)

    def __repr__(self) -> str:
        return f"<DAG {len(self)} nodes, {len(self.edges)} edges>"

    def upstream(self, node: str) -> list[str]:
        """Direct dependencies of ``node``."""
        self._require(node)
        return list(self._up[node])

    def downstream(self, node: str) -> list[str]:
        """Steps that consume ``node`` directly."""
        self._require(node)
        return list(self._down[node])

    def roots(self) -> list[str]:
        return [n for n in self._index if not self._up[n]]

    def leaves(self) -> list[str]:
        return [n for n in self._index if not self._down[n]]

    def _walk(self, starts: Iterable[str], adjacency: dict[str, list[str]]) -> set[str]:
        seen: set[str] = set()
        stack = []
        for start in starts:
            self._require(start)
            stack.extend(adjacency[start])
        while stack:
            node = stack.pop()
            if node not in seen:
                seen.add(node)
                stack.extend(adjacency[node])
        return seen

    def ancestors(self, node: str | Iterable[str]) -> set[str]:
        """All transitive upstream steps (excluding the start nodes themselves)."""
        starts = [node] if isinstance(node, str) else list(node)
        return self._walk(starts, self._up) - set(starts)

    def descendants(self, node: str | Iterable[str]) -> set[str]:
        """All transitive downstream steps (excluding the start nodes themselves)."""
        starts = [node] if isinstance(node, str) else list(node)
        return self._walk(starts, self._down) - set(starts)

    def ordered(self, nodes: Iterable[str]) -> list[str]:
        """``nodes`` sorted in topological order."""
        wanted = set(nodes)
        return [n for n in self.topological_order() if n in wanted]

    # -- cycles and ordering -----------------------------------------------

    def find_cycle(self) -> list[str] | None:
        """A cycle as ``[a, b, ..., a]`` or ``None`` if the graph is acyclic."""
        white, grey, black = 0, 1, 2
        color = dict.fromkeys(self._index, white)
        for start in self._index:
            if color[start] != white:
                continue
            path: list[str] = [start]
            iterators = [iter(self._down[start])]
            color[start] = grey
            while iterators:
                child = next(iterators[-1], None)
                if child is None:
                    color[path.pop()] = black
                    iterators.pop()
                    continue
                if color[child] == grey:
                    return path[path.index(child):] + [child]
                if color[child] == white:
                    color[child] = grey
                    path.append(child)
                    iterators.append(iter(self._down[child]))
        return None

    @property
    def is_acyclic(self) -> bool:
        return self.find_cycle() is None

    def topological_order(self) -> list[str]:
        """Kahn's algorithm, preferring earlier-inserted nodes among the ready ones."""
        indegree = {n: len(self._up[n]) for n in self._index}
        ready = [(self._index[n], n) for n, deg in indegree.items() if deg == 0]
        heapq.heapify(ready)
        order: list[str] = []
        while ready:
            _, node = heapq.heappop(ready)
            order.append(node)
            for child in self._down[node]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    heapq.heappush(ready, (self._index[child], child))
        if len(order) != len(self._index):
            raise CycleError(self.find_cycle() or sorted(set(self._index) - set(order)))
        return order

    def depths(self) -> dict[str, int]:
        """Longest distance from any root, per node (roots have depth 0)."""
        depth: dict[str, int] = {}
        for node in self.topological_order():
            depth[node] = max((depth[u] + 1 for u in self._up[node]), default=0)
        return depth

    def levels(self) -> list[list[str]]:
        """Groups of nodes that can run in parallel, in execution order."""
        depth = self.depths()
        if not depth:
            return []
        levels: list[list[str]] = [[] for _ in range(max(depth.values()) + 1)]
        for node in self._index:
            levels[depth[node]].append(node)
        return levels

    def critical_path(self, durations: Mapping[str, float]) -> tuple[list[str], float]:
        """Longest-duration chain given per-node durations (missing ones count as 0)."""
        best: dict[str, tuple[float, str | None]] = {}
        for node in self.topological_order():
            cost = float(durations.get(node, 0.0))
            previous = max(((best[u][0], u) for u in self._up[node]), default=(0.0, None))
            best[node] = (previous[0] + cost, previous[1])
        if not best:
            return [], 0.0
        end = max(best, key=lambda n: (best[n][0], -self._index[n]))
        total = best[end][0]
        path = [end]
        while best[path[-1]][1] is not None:
            path.append(best[path[-1]][1])  # type: ignore[arg-type]
        return list(reversed(path)), total

    # -- derived graphs -----------------------------------------------------

    def subgraph(self, nodes: Iterable[str]) -> "DAG":
        """Induced subgraph over ``nodes`` (edges between them only)."""
        keep = set(nodes)
        for node in keep:
            self._require(node)
        ordered = [n for n in self._index if n in keep]
        edges = [(u, d) for u, d in self.edges if u in keep and d in keep]
        return DAG(ordered, edges)

    def with_upstream(self, nodes: Iterable[str]) -> set[str]:
        nodes = set(nodes)
        return nodes | self.ancestors(nodes)

    def with_downstream(self, nodes: Iterable[str]) -> set[str]:
        nodes = set(nodes)
        return nodes | self.descendants(nodes)

    def reversed(self) -> "DAG":
        return DAG(self.nodes, [(d, u) for u, d in self.edges])

    def transitive_reduction(self) -> "DAG":
        """Graph without edges implied by longer paths (useful for diagrams)."""
        reduced = DAG(self.nodes)
        for node in self.topological_order():
            direct = self._up[node]
            implied: set[str] = set()
            for upstream in direct:
                implied |= self.ancestors(upstream)
            for upstream in direct:
                if upstream not in implied:
                    reduced.add_edge(upstream, node)
        return reduced

    def to_dict(self) -> dict[str, Any]:
        return {"nodes": self.nodes, "edges": [list(e) for e in self.edges]}
