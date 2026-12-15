"""Abstract syntax tree for SQL expressions.

Expression nodes are immutable dataclasses.  The same classes describe the
parser's output and, after name resolution, the *bound* expressions stored in
logical plans: the binder replaces :class:`ColumnRef` with :class:`InputRef`
(a position in the input row) or :class:`OuterRef` (a position in the row of
an enclosing query), parameters with literals and subqueries with
:class:`SubqueryExpr`, which carries a logical plan.

Every node renders itself back to SQL text with :meth:`Node.to_sql`.  The
rendering is used for default output column names, EXPLAIN output and error
messages, so it is precedence-aware and only adds parentheses when needed.
"""

from __future__ import annotations

import abc
import dataclasses
import datetime as _dt
import decimal
from typing import Any, Callable, ClassVar, Iterator, TypeVar

from ..core.types import DataType, type_of
from .lexer import quote_identifier, quote_string


N = TypeVar("N", bound="Node")

COMPARISON_OPS = frozenset({"=", "<>", "<", "<=", ">", ">="})
ARITHMETIC_OPS = frozenset({"+", "-", "*", "/", "%"})

# Binding strength used when rendering; larger binds tighter.
_PRECEDENCE = {
    "OR": 1,
    "AND": 2,
    "NOT": 3,
    "=": 4, "<>": 4, "<": 4, "<=": 4, ">": 4, ">=": 4,
    "||": 5,
    "+": 6, "-": 6,
    "*": 7, "/": 7, "%": 7,
}
_PREDICATE_PRECEDENCE = 4
_ATOM_PRECEDENCE = 10


@dataclasses.dataclass(frozen=True)
class Node(abc.ABC):
    """Base class for expression-level syntax nodes.

    ``pos`` is the character offset in the source text (``-1`` when unknown)
    and is ignored by equality so that structurally identical expressions
    compare equal regardless of where they were written.
    """

    pos: int = dataclasses.field(default=-1, compare=False, repr=False, kw_only=True)

    def children(self) -> Iterator["Node"]:
        """Direct child nodes (subquery plans and statements are not children)."""
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if isinstance(value, Node):
                yield value
            elif isinstance(value, tuple):
                for item in value:
                    if isinstance(item, Node):
                        yield item

    def walk(self) -> Iterator["Node"]:
        """Pre-order traversal of this node and its descendants."""
        yield self
        for child in self.children():
            yield from child.walk()

    @property
    def precedence(self) -> int:
        return _ATOM_PRECEDENCE

    @abc.abstractmethod
    def to_sql(self) -> str:
        """Render the node as SQL text."""

    def __str__(self) -> str:
        return self.to_sql()
