"""Abstract syntax tree for row expressions.

Nodes are frozen dataclasses: they compare by structure (source positions are
ignored) and can be shared freely between trees.  Each class lists the names
of its child-bearing fields in ``_children`` so that generic traversal
(:meth:`Node.children`, :meth:`Node.replace_children`, :func:`walk`) and the
:class:`NodeVisitor` / :class:`NodeTransformer` bases work for every node
type without per-class boilerplate.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, ClassVar, Generic, Iterator, TypeVar

from ..core.types import DataType, type_of

T = TypeVar("T")

ARITHMETIC_OPS = frozenset({"+", "-", "*", "/", "%"})
BINARY_OPS = ARITHMETIC_OPS | {"||"}
COMPARISON_OPS = frozenset({"=", "!=", "<", "<=", ">", ">="})
#: Comparison spelled with its operands swapped (``a < b`` == ``b > a``).
FLIPPED_COMPARISON = {"=": "=", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
#: Logical complement of each comparison under three-valued logic.
NEGATED_COMPARISON = {"=": "!=", "!=": "=", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}


@dataclasses.dataclass(frozen=True)
class Node:
    """Base class of all expression nodes.

    ``pos`` and ``end`` delimit the source span the node was parsed from
    (``-1`` for synthesised nodes); they do not take part in equality.
    """

    pos: int = dataclasses.field(default=-1, compare=False, repr=False, kw_only=True)
    end: int = dataclasses.field(default=-1, compare=False, repr=False, kw_only=True)

    _children: ClassVar[tuple[str, ...]] = ()

    def children(self) -> tuple["Node", ...]:
        """Direct child nodes in evaluation order."""
        result: list[Node] = []
        for name in self._children:
            value = getattr(self, name)
            if isinstance(value, tuple):
                result.extend(value)
            elif value is not None:
                result.append(value)
        return tuple(result)

    def replace_children(self, fn: Callable[["Node"], "Node"]) -> "Node":
        """Return a copy with ``fn`` applied to every child (``self`` if unchanged)."""
        changes: dict[str, Any] = {}
        for name in self._children:
            value = getattr(self, name)
            if isinstance(value, tuple):
                new_items = tuple(fn(item) for item in value)
                if any(a is not b for a, b in zip(new_items, value)):
                    changes[name] = new_items
            elif value is not None:
                new_value = fn(value)
                if new_value is not value:
                    changes[name] = new_value
        return dataclasses.replace(self, **changes) if changes else self

    def at(self, pos: int, end: int) -> "Node":
        """Return a copy carrying the given source span."""
        return dataclasses.replace(self, pos=pos, end=end)

    def __str__(self) -> str:
        from .printer import to_source

        return to_source(self)
