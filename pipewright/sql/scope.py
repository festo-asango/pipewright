"""Name resolution scopes.

A :class:`Scope` lists the columns visible at one point of a query, each
with the table name or alias qualifying it.  Scopes chain through
:attr:`Scope.parent` so subqueries can reference enclosing queries; such
references resolve to :class:`~pipewright.sql.ast.OuterRef` nodes.  Names
match exactly first and case-insensitively second, two unqualified matches
in one scope are ambiguous, and columns merged by ``JOIN ... USING``
resolve to the merged value.
"""

from __future__ import annotations

import dataclasses
from typing import Iterable, Sequence

from ..core.errors import QueryError, suggest
from ..core.types import DataType
from .ast import ColumnRef, Expr, InputRef, Node, OuterRef, shift_inputs, transform

__all__ = ["Scope", "ScopeColumn", "with_hint"]


@dataclasses.dataclass(frozen=True)
class ScopeColumn:
    """A column visible in a scope; ``hidden`` columns are skipped by ``*``."""

    name: str
    table: str | None = None
    dtype: DataType = DataType.ANY
    hidden: bool = False


def with_hint(message: str, hint: str | None) -> str:
    """Append a "did you mean" suggestion to ``message`` when there is one."""
    return f"{message}; did you mean {hint}?" if hint else message


def _matches(candidate: str | None, wanted: str, exact: bool) -> bool:
    if candidate is None:
        return False
    return candidate == wanted if exact else candidate.lower() == wanted.lower()


def _to_outer(expr: Expr, depth: int) -> Expr:
    def step(node: Node) -> Node:
        if isinstance(node, InputRef):
            return OuterRef(depth, node.index, node.name, node.dtype, node.table)
        if isinstance(node, OuterRef):
            return dataclasses.replace(node, depth=node.depth + depth)
        return node

    return transform(expr, step)


class Scope:
    """Columns visible to expressions at one level of a query."""

    def __init__(
        self,
        columns: Sequence[ScopeColumn] = (),
        parent: "Scope | None" = None,
        *,
        using: dict[str, Expr] | None = None,
        source: str | None = None,
    ) -> None:
        self.columns = list(columns)
        self.parent = parent
        self.using: dict[str, Expr] = dict(using or {})
        self.source = source

    def __repr__(self) -> str:
        names = ", ".join(f"{c.table}.{c.name}" if c.table else c.name for c in self.columns)
        return f"<Scope [{names}]>"

    @property
    def width(self) -> int:
        return len(self.columns)

    def tables(self) -> list[str]:
        """Distinct qualifiers in column order."""
        seen: list[str] = []
        for column in self.columns:
            if column.table is not None and column.table not in seen:
                seen.append(column.table)
        return seen
