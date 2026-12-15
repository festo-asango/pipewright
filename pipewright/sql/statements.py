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
