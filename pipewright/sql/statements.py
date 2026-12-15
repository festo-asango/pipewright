"""Abstract syntax tree for SQL statements and query blocks.

Statements reference expressions from :mod:`pipewright.sql.ast` but are not
expression nodes themselves, so expression traversals never descend into
subqueries.  Every class renders back to SQL with :meth:`to_sql`; parsing
the rendered text yields an equal tree, which makes the renderer a handy
formatter.
"""

from __future__ import annotations

import abc
import dataclasses
from typing import Union

from ..core.types import DataType
from .ast import Expr, SortItem
from .lexer import quote_identifier



@dataclasses.dataclass(frozen=True)
class Statement(abc.ABC):
    """Base class for statements; ``pos`` is the offset of the first token."""

    pos: int = dataclasses.field(default=-1, compare=False, repr=False, kw_only=True)

    @abc.abstractmethod
    def to_sql(self) -> str:
        """Render the statement as SQL text."""

    def __str__(self) -> str:
        return self.to_sql()


def _name(name: str) -> str:
    return quote_identifier(name)


def _alias(alias: str | None, columns: tuple[str, ...] = ()) -> str:
    if alias is None:
        return ""
    text = f" AS {_name(alias)}"
    if columns:
        text += "(" + ", ".join(_name(c) for c in columns) + ")"
    return text


@dataclasses.dataclass(frozen=True)
class SelectItem(Statement):
    """One entry of a select list (``expr [AS alias]``)."""

    expr: Expr
    alias: str | None = None

    def to_sql(self) -> str:
        return self.expr.to_sql() + _alias(self.alias)


@dataclasses.dataclass(frozen=True)
class TableRef(Statement):
    """A named table (or common table expression) in ``FROM``."""

    name: str
    alias: str | None = None

    def to_sql(self) -> str:
        return _name(self.name) + _alias(self.alias)


@dataclasses.dataclass(frozen=True)
class SubqueryRef(Statement):
    """A derived table: ``(query) AS alias(col, ...)``."""

    query: "Query"
    alias: str | None = None
    column_aliases: tuple[str, ...] = ()

    def to_sql(self) -> str:
        return f"({self.query.to_sql()})" + _alias(self.alias, self.column_aliases)


@dataclasses.dataclass(frozen=True)
class JoinRef(Statement):
    """A join of two ``FROM`` items.

    ``kind`` is ``inner``, ``left``, ``right``, ``full`` or ``cross``.  At
    most one of ``condition`` (``ON``) and ``using`` is set.
    """

    left: "FromItem"
    right: "FromItem"
    kind: str = "inner"
    condition: Expr | None = None
    using: tuple[str, ...] | None = None

    def to_sql(self) -> str:
        keyword = {
            "inner": "JOIN",
            "left": "LEFT JOIN",
            "right": "RIGHT JOIN",
            "full": "FULL JOIN",
            "cross": "CROSS JOIN",
        }[self.kind]
        right = self.right.to_sql()
        if isinstance(self.right, JoinRef):
            right = f"({right})"
        text = f"{self.left.to_sql()} {keyword} {right}"
        if self.condition is not None:
            text += f" ON {self.condition.to_sql()}"
        elif self.using is not None:
            text += " USING (" + ", ".join(_name(c) for c in self.using) + ")"
        return text


FromItem = Union[TableRef, SubqueryRef, JoinRef]


@dataclasses.dataclass(frozen=True)
class Select(Statement):
    """A ``SELECT`` block without ``ORDER BY``/``LIMIT`` (see :class:`Query`)."""

    items: tuple[SelectItem, ...]
    from_: FromItem | None = None
    where: Expr | None = None
    group_by: tuple[Expr, ...] = ()
    having: Expr | None = None
    distinct: bool = False

    def to_sql(self) -> str:
        parts = ["SELECT"]
        if self.distinct:
            parts.append("DISTINCT")
        parts.append(", ".join(item.to_sql() for item in self.items))
        if self.from_ is not None:
            parts.append("FROM " + self.from_.to_sql())
        if self.where is not None:
            parts.append("WHERE " + self.where.to_sql())
        if self.group_by:
            parts.append("GROUP BY " + ", ".join(e.to_sql() for e in self.group_by))
        if self.having is not None:
            parts.append("HAVING " + self.having.to_sql())
        return " ".join(parts)
