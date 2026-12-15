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


@dataclasses.dataclass(frozen=True)
class Values(Statement):
    """A ``VALUES (...), (...)`` row constructor used as a query body."""

    rows: tuple[tuple[Expr, ...], ...]

    def to_sql(self) -> str:
        rows = ", ".join("(" + ", ".join(e.to_sql() for e in row) + ")" for row in self.rows)
        return f"VALUES {rows}"


@dataclasses.dataclass(frozen=True)
class SetOperation(Statement):
    """``left UNION|INTERSECT|EXCEPT [ALL] right``."""

    op: str
    left: "QueryBody"
    right: "QueryBody"
    all: bool = False

    def to_sql(self) -> str:
        keyword = self.op.upper() + (" ALL" if self.all else "")
        precedence = _SET_PRECEDENCE[self.op]
        left = _set_operand_sql(self.left, precedence, is_right=False)
        right = _set_operand_sql(self.right, precedence, is_right=True)
        return f"{left} {keyword} {right}"


_SET_PRECEDENCE = {"union": 1, "except": 1, "intersect": 2}


def _set_operand_sql(body: "QueryBody", precedence: int, is_right: bool) -> str:
    text = body.to_sql()
    if isinstance(body, Query):
        return f"({text})"
    if isinstance(body, SetOperation):
        inner = _SET_PRECEDENCE[body.op]
        if inner < precedence or (is_right and inner == precedence):
            return f"({text})"
    return text


@dataclasses.dataclass(frozen=True)
class CommonTableExpr(Statement):
    """``name [(columns)] AS (query)`` inside a ``WITH`` clause."""

    name: str
    query: "Query"
    columns: tuple[str, ...] = ()

    def to_sql(self) -> str:
        cols = "(" + ", ".join(_name(c) for c in self.columns) + ")" if self.columns else ""
        return f"{_name(self.name)}{cols} AS ({self.query.to_sql()})"


@dataclasses.dataclass(frozen=True)
class Query(Statement):
    """A complete query: optional ``WITH``, a body, ``ORDER BY`` and ``LIMIT``."""

    body: "QueryBody"
    order_by: tuple[SortItem, ...] = ()
    limit: Expr | None = None
    offset: Expr | None = None
    ctes: tuple[CommonTableExpr, ...] = ()

    @property
    def is_simple(self) -> bool:
        """True when the query only wraps its body (no WITH/ORDER/LIMIT)."""
        return not (self.order_by or self.limit is not None or self.offset is not None or self.ctes)

    def to_sql(self) -> str:
        parts = []
        if self.ctes:
            parts.append("WITH " + ", ".join(c.to_sql() for c in self.ctes))
        parts.append(_body_sql(self.body))
        if self.order_by:
            parts.append("ORDER BY " + ", ".join(s.to_sql() for s in self.order_by))
        if self.limit is not None:
            parts.append("LIMIT " + self.limit.to_sql())
        if self.offset is not None:
            parts.append("OFFSET " + self.offset.to_sql())
        return " ".join(parts)


QueryBody = Union[Select, Values, SetOperation, Query]


def _body_sql(body: QueryBody) -> str:
    text = body.to_sql()
    return f"({text})" if isinstance(body, Query) else text


@dataclasses.dataclass(frozen=True)
class ColumnDef(Statement):
    """A column in ``CREATE TABLE`` with its ``NOT NULL`` and ``DEFAULT`` options."""

    name: str
    dtype: DataType
    type_name: str = ""
    not_null: bool = False
    default: Expr | None = None

    def to_sql(self) -> str:
        parts = [_name(self.name), self.type_name or self.dtype.value.upper()]
        if self.not_null:
            parts.append("NOT NULL")
        if self.default is not None:
            parts.append("DEFAULT " + self.default.to_sql())
        return " ".join(parts)


@dataclasses.dataclass(frozen=True)
class CreateTable(Statement):
    """``CREATE TABLE [IF NOT EXISTS] name (column, ...)`` or ``... AS query``."""

    name: str
    columns: tuple[ColumnDef, ...] = ()
    query: Query | None = None
    if_not_exists: bool = False

    def to_sql(self) -> str:
        head = "CREATE TABLE "
        if self.if_not_exists:
            head += "IF NOT EXISTS "
        head += _name(self.name)
        if self.query is not None:
            return f"{head} AS {self.query.to_sql()}"
        return f"{head} ({', '.join(c.to_sql() for c in self.columns)})"


@dataclasses.dataclass(frozen=True)
class DropTable(Statement):
    """``DROP TABLE [IF EXISTS] name, ...``."""

    names: tuple[str, ...]
    if_exists: bool = False

    def to_sql(self) -> str:
        return "DROP TABLE " + ("IF EXISTS " if self.if_exists else "") + ", ".join(_name(n) for n in self.names)


@dataclasses.dataclass(frozen=True)
class Insert(Statement):
    """``INSERT INTO table [(columns)] VALUES ... | query``."""

    table: str
    source: Query
    columns: tuple[str, ...] = ()

    def to_sql(self) -> str:
        cols = " (" + ", ".join(_name(c) for c in self.columns) + ")" if self.columns else ""
        return f"INSERT INTO {_name(self.table)}{cols} {self.source.to_sql()}"


@dataclasses.dataclass(frozen=True)
class Update(Statement):
    """``UPDATE table [AS alias] SET col = expr, ... [WHERE cond]``."""

    table: str
    assignments: tuple[tuple[str, Expr], ...]
    where: Expr | None = None
    alias: str | None = None

    def to_sql(self) -> str:
        sets = ", ".join(f"{_name(col)} = {expr.to_sql()}" for col, expr in self.assignments)
        text = f"UPDATE {_name(self.table)}{_alias(self.alias)} SET {sets}"
        if self.where is not None:
            text += " WHERE " + self.where.to_sql()
        return text


@dataclasses.dataclass(frozen=True)
class Delete(Statement):
    """``DELETE FROM table [AS alias] [WHERE cond]``."""

    table: str
    where: Expr | None = None
    alias: str | None = None

    def to_sql(self) -> str:
        text = f"DELETE FROM {_name(self.table)}{_alias(self.alias)}"
        if self.where is not None:
            text += " WHERE " + self.where.to_sql()
        return text


@dataclasses.dataclass(frozen=True)
class Explain(Statement):
    """``EXPLAIN query``: describe the optimized plan instead of running it."""

    statement: Query

    def to_sql(self) -> str:
        return "EXPLAIN " + self.statement.to_sql()
