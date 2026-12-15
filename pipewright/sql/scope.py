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

    def ref(self, index: int) -> InputRef:
        column = self.columns[index]
        return InputRef(index, column.name, column.dtype, column.table)

    def with_parent(self, parent: "Scope | None") -> "Scope":
        return Scope(self.columns, parent, using=self.using, source=self.source)

    # -- resolution -----------------------------------------------------------

    def resolve(self, ref: ColumnRef) -> Expr:
        """Bind ``ref`` to an :class:`InputRef` or :class:`OuterRef`."""
        if len(ref.parts) > 2:
            raise QueryError(
                f"column reference {ref.to_sql()} has too many parts",
                source=self.source,
                position=ref.pos,
            )
        scope: Scope | None = self
        depth = 0
        while scope is not None:
            found = scope._resolve_local(ref)
            if found is not None:
                return found if depth == 0 else _to_outer(found, depth)
            scope = scope.parent
            depth += 1
        raise self._unknown(ref)

    def _resolve_local(self, ref: ColumnRef) -> Expr | None:
        name = ref.name
        qualifier = ref.qualifier
        if qualifier is None:
            for exact in (True, False):
                using = [key for key in self.using if _matches(key, name, exact)]
                if len(using) == 1:
                    return self.using[using[0]]
                matches = [i for i, c in enumerate(self.columns) if not c.hidden and _matches(c.name, name, exact)]
                if len(matches) == 1:
                    return self.ref(matches[0])
                if len(matches) > 1:
                    tables = sorted({self.columns[i].table or "?" for i in matches})
                    raise QueryError(
                        f"column reference {name!r} is ambiguous; qualify it with one of: {', '.join(tables)}",
                        source=self.source,
                        position=ref.pos,
                    )
            return None
        for exact in (True, False):
            owners = [i for i, c in enumerate(self.columns) if _matches(c.table, qualifier, exact)]
            if not owners:
                continue
            for name_exact in (True, False):
                matches = [i for i in owners if _matches(self.columns[i].name, name, name_exact)]
                if len(matches) == 1:
                    return self.ref(matches[0])
                if len(matches) > 1:
                    raise QueryError(
                        f"column reference {ref.to_sql()} is ambiguous",
                        source=self.source,
                        position=ref.pos,
                    )
            hint = suggest(name, [self.columns[i].name for i in owners])
            message = with_hint(f"table {qualifier!r} has no column {name!r}", hint and f"{qualifier}.{hint}")
            raise QueryError(message, source=self.source, position=ref.pos)
        return None

    def _unknown(self, ref: ColumnRef) -> QueryError:
        candidates: list[str] = []
        scope: Scope | None = self
        while scope is not None:
            candidates.extend(c.name for c in scope.columns if not c.hidden)
            scope = scope.parent
        if ref.qualifier is not None:
            known = self._all_tables()
            if ref.qualifier not in known:
                return self._missing_table(ref.qualifier, known, ref.pos)
        hint = suggest(ref.name, candidates)
        message = with_hint(f"unknown column {ref.to_sql()}", hint and repr(hint))
        return QueryError(message, source=self.source, position=ref.pos)

    def _missing_table(self, qualifier: str, known: list[str], position: int) -> QueryError:
        hint = suggest(qualifier, known)
        message = with_hint(f"missing FROM-clause entry for table {qualifier!r}", hint and repr(hint))
        return QueryError(message, source=self.source, position=position)

    def _all_tables(self) -> list[str]:
        tables: list[str] = []
        scope: Scope | None = self
        while scope is not None:
            tables.extend(scope.tables())
            scope = scope.parent
        return tables

    # -- star expansion -----------------------------------------------------------

    def star(self, qualifier: str | None = None, *, position: int = -1) -> list[tuple[Expr, str]]:
        """Expressions and names selected by ``*`` or ``qualifier.*``.

        ``*`` lists the merged ``USING`` columns first, then every column that
        is not hidden; ``t.*`` lists all columns qualified by ``t``.
        """
        if qualifier is None:
            merged = [(expr, name) for name, expr in self.using.items()]
            return merged + [(self.ref(i), c.name) for i, c in enumerate(self.columns) if not c.hidden]
        for exact in (True, False):
            matches = [i for i, c in enumerate(self.columns) if _matches(c.table, qualifier, exact)]
            if matches:
                return [(self.ref(i), self.columns[i].name) for i in matches]
        raise self._missing_table(qualifier, self.tables(), position)

    @classmethod
    def merge(cls, left: "Scope", right: "Scope", parent: "Scope | None", hidden: Iterable[int] = ()) -> "Scope":
        """Scope of a join: left columns, then right columns.

        ``hidden`` lists positions (in the combined layout) that ``*`` skips,
        such as the duplicate side of a ``USING`` column.
        """
        hide = set(hidden)
        columns = [
            dataclasses.replace(column, hidden=column.hidden or index in hide)
            for index, column in enumerate([*left.columns, *right.columns])
        ]
        using = dict(left.using)
        for name, expr in right.using.items():
            using.setdefault(name, shift_inputs(expr, len(left.columns)))
        return cls(columns, parent, using=using, source=left.source or right.source)
