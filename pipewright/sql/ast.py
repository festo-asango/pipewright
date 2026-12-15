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


class Expr(Node):
    """Marker base class for nodes that produce a value."""


def _wrap(node: Node, precedence: int) -> str:
    text = node.to_sql()
    return f"({text})" if node.precedence < precedence else text


@dataclasses.dataclass(frozen=True)
class Literal(Expr):
    """A constant value together with its logical type."""

    value: Any
    dtype: DataType = DataType.ANY

    def to_sql(self) -> str:
        value = self.value
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        if isinstance(value, str):
            return quote_string(value)
        if isinstance(value, _dt.datetime):
            return f"TIMESTAMP {quote_string(value.isoformat(sep=' '))}"
        if isinstance(value, _dt.date):
            return f"DATE {quote_string(value.isoformat())}"
        if isinstance(value, _dt.time):
            return f"TIME {quote_string(value.isoformat())}"
        if isinstance(value, _dt.timedelta):
            return f"CAST('{value.total_seconds()!r}s' AS INTERVAL)"
        if isinstance(value, (int, float, decimal.Decimal)):
            return repr(value) if isinstance(value, float) else str(value)
        return quote_string(str(value))

    @property
    def precedence(self) -> int:
        if isinstance(self.value, (int, float, decimal.Decimal)) and not isinstance(self.value, bool) and self.value < 0:
            return _PRECEDENCE["*"] + 1
        return _ATOM_PRECEDENCE


def literal(value: Any, dtype: DataType | None = None, *, pos: int = -1) -> Literal:
    """Build a :class:`Literal`, inferring its type from the Python value."""
    return Literal(value, dtype if dtype is not None else type_of(value), pos=pos)


@dataclasses.dataclass(frozen=True)
class Parameter(Expr):
    """A query parameter: ``:name`` (``name`` set) or ``?`` (``index`` set)."""

    name: str | None = None
    index: int | None = None

    def to_sql(self) -> str:
        return f":{self.name}" if self.name is not None else "?"


@dataclasses.dataclass(frozen=True)
class ColumnRef(Expr):
    """A possibly qualified column name such as ``t.amount``."""

    parts: tuple[str, ...]

    @property
    def name(self) -> str:
        return self.parts[-1]

    @property
    def qualifier(self) -> str | None:
        return self.parts[-2] if len(self.parts) > 1 else None

    def to_sql(self) -> str:
        return ".".join(quote_identifier(p) for p in self.parts)


@dataclasses.dataclass(frozen=True)
class Star(Expr):
    """``*`` or ``table.*`` in a select list."""

    qualifier: str | None = None

    def to_sql(self) -> str:
        return f"{quote_identifier(self.qualifier)}.*" if self.qualifier else "*"


@dataclasses.dataclass(frozen=True)
class UnaryOp(Expr):
    """Prefix operator: ``NOT``, ``-`` or ``+``."""

    op: str
    operand: Expr

    @property
    def precedence(self) -> int:
        return _PRECEDENCE["NOT"] if self.op == "NOT" else _PRECEDENCE["*"] + 1

    def to_sql(self) -> str:
        if self.op == "NOT":
            return f"NOT {_wrap(self.operand, self.precedence)}"
        return f"{self.op}{_wrap(self.operand, self.precedence + 1)}"


@dataclasses.dataclass(frozen=True)
class BinaryOp(Expr):
    """Infix operator: arithmetic, comparison, ``||``, ``AND`` or ``OR``."""

    op: str
    left: Expr
    right: Expr

    @property
    def precedence(self) -> int:
        return _PRECEDENCE[self.op]

    def to_sql(self) -> str:
        prec = self.precedence
        # Left-associative: the right operand needs parentheses at equal precedence.
        return f"{_wrap(self.left, prec)} {self.op} {_wrap(self.right, prec + 1)}"


@dataclasses.dataclass(frozen=True)
class SortItem(Node):
    """An ``ORDER BY`` key.  ``nulls_first=None`` means the default placement."""

    expr: Expr
    descending: bool = False
    nulls_first: bool | None = None

    @property
    def effective_nulls_first(self) -> bool:
        """Nulls sort as the largest value: last ascending, first descending."""
        return self.descending if self.nulls_first is None else self.nulls_first

    def to_sql(self) -> str:
        text = self.expr.to_sql()
        if self.descending:
            text += " DESC"
        if self.nulls_first is not None:
            text += " NULLS FIRST" if self.nulls_first else " NULLS LAST"
        return text


@dataclasses.dataclass(frozen=True)
class WindowSpec(Node):
    """The ``OVER (...)`` clause of a window function call."""

    partition_by: tuple[Expr, ...] = ()
    order_by: tuple[SortItem, ...] = ()

    def to_sql(self) -> str:
        parts = []
        if self.partition_by:
            parts.append("PARTITION BY " + ", ".join(e.to_sql() for e in self.partition_by))
        if self.order_by:
            parts.append("ORDER BY " + ", ".join(s.to_sql() for s in self.order_by))
        return " ".join(parts)


@dataclasses.dataclass(frozen=True)
class FunctionCall(Expr):
    """A scalar, aggregate or window function call.

    ``star`` marks ``COUNT(*)``; ``distinct`` marks ``f(DISTINCT x)`` and
    ``window`` holds the ``OVER`` clause.  Names are stored in lower case.
    """

    name: str
    args: tuple[Expr, ...] = ()
    distinct: bool = False
    star: bool = False
    window: WindowSpec | None = None

    def to_sql(self) -> str:
        if self.star:
            inner = "*"
        else:
            inner = ", ".join(a.to_sql() for a in self.args)
            if self.distinct:
                inner = "DISTINCT " + inner
        text = f"{self.name}({inner})"
        if self.window is not None:
            text += f" OVER ({self.window.to_sql()})"
        return text


@dataclasses.dataclass(frozen=True)
class WhenClause(Node):
    """One ``WHEN condition THEN result`` arm of a ``CASE`` expression."""

    condition: Expr
    result: Expr

    def to_sql(self) -> str:
        return f"WHEN {self.condition.to_sql()} THEN {self.result.to_sql()}"


@dataclasses.dataclass(frozen=True)
class Case(Expr):
    """Simple (``operand`` set) or searched ``CASE`` expression."""

    operand: Expr | None
    whens: tuple[WhenClause, ...]
    default: Expr | None = None

    def to_sql(self) -> str:
        parts = ["CASE"]
        if self.operand is not None:
            parts.append(self.operand.to_sql())
        parts.extend(w.to_sql() for w in self.whens)
        if self.default is not None:
            parts.append(f"ELSE {self.default.to_sql()}")
        parts.append("END")
        return " ".join(parts)


@dataclasses.dataclass(frozen=True)
class Cast(Expr):
    """``CAST(operand AS type)``; ``type_name`` keeps the spelling for display."""

    operand: Expr
    dtype: DataType
    type_name: str = ""

    def to_sql(self) -> str:
        return f"CAST({self.operand.to_sql()} AS {self.type_name or self.dtype.value.upper()})"


@dataclasses.dataclass(frozen=True)
class InList(Expr):
    """``operand [NOT] IN (item, ...)``."""

    operand: Expr
    items: tuple[Expr, ...]
    negated: bool = False

    precedence: ClassVar[int] = _PREDICATE_PRECEDENCE

    def to_sql(self) -> str:
        keyword = "NOT IN" if self.negated else "IN"
        items = ", ".join(i.to_sql() for i in self.items)
        return f"{_wrap(self.operand, 5)} {keyword} ({items})"


@dataclasses.dataclass(frozen=True)
class Between(Expr):
    """``operand [NOT] BETWEEN low AND high`` (inclusive)."""

    operand: Expr
    low: Expr
    high: Expr
    negated: bool = False

    precedence: ClassVar[int] = _PREDICATE_PRECEDENCE

    def to_sql(self) -> str:
        keyword = "NOT BETWEEN" if self.negated else "BETWEEN"
        return f"{_wrap(self.operand, 5)} {keyword} {_wrap(self.low, 5)} AND {_wrap(self.high, 5)}"


@dataclasses.dataclass(frozen=True)
class Like(Expr):
    """``operand [NOT] LIKE|ILIKE pattern [ESCAPE escape]``."""

    operand: Expr
    pattern: Expr
    negated: bool = False
    case_insensitive: bool = False
    escape: Expr | None = None

    precedence: ClassVar[int] = _PREDICATE_PRECEDENCE

    def to_sql(self) -> str:
        keyword = "ILIKE" if self.case_insensitive else "LIKE"
        if self.negated:
            keyword = "NOT " + keyword
        text = f"{_wrap(self.operand, 5)} {keyword} {_wrap(self.pattern, 5)}"
        if self.escape is not None:
            text += f" ESCAPE {self.escape.to_sql()}"
        return text


@dataclasses.dataclass(frozen=True)
class IsNull(Expr):
    """``operand IS [NOT] NULL``."""

    operand: Expr
    negated: bool = False

    precedence: ClassVar[int] = _PREDICATE_PRECEDENCE

    def to_sql(self) -> str:
        return f"{_wrap(self.operand, 5)} IS {'NOT ' if self.negated else ''}NULL"


@dataclasses.dataclass(frozen=True)
class Exists(Expr):
    """``[NOT] EXISTS (query)``; ``query`` is a parsed statement."""

    query: Any
    negated: bool = False

    def to_sql(self) -> str:
        return f"{'NOT ' if self.negated else ''}EXISTS ({self.query.to_sql()})"


@dataclasses.dataclass(frozen=True)
class InSubquery(Expr):
    """``operand [NOT] IN (query)``."""

    operand: Expr
    query: Any
    negated: bool = False

    precedence: ClassVar[int] = _PREDICATE_PRECEDENCE

    def to_sql(self) -> str:
        keyword = "NOT IN" if self.negated else "IN"
        return f"{_wrap(self.operand, 5)} {keyword} ({self.query.to_sql()})"


@dataclasses.dataclass(frozen=True)
class ScalarSubquery(Expr):
    """A parenthesised query used as a single value."""

    query: Any

    def to_sql(self) -> str:
        return f"({self.query.to_sql()})"


# ---------------------------------------------------------------------------
# Bound nodes, produced by the binder and found only in logical plans.
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class InputRef(Expr):
    """Reference to position ``index`` of the operator's input row.

    Only ``index`` takes part in equality; ``name``, ``table`` and ``dtype``
    are carried for display and type inference.  ``derived`` marks a
    reference to a computed column (an aggregate, a window function or a
    grouping expression) whose ``name`` is the SQL text of that expression.
    """

    index: int
    name: str = dataclasses.field(default="", compare=False)
    dtype: DataType = dataclasses.field(default=DataType.ANY, compare=False)
    table: str | None = dataclasses.field(default=None, compare=False)
    derived: bool = dataclasses.field(default=False, compare=False)

    def to_sql(self) -> str:
        if self.derived and self.name:
            return self.name
        name = quote_identifier(self.name) if self.name else f"#{self.index}"
        return f"{quote_identifier(self.table)}.{name}" if self.table else name


@dataclasses.dataclass(frozen=True)
class OuterRef(Expr):
    """Reference to the row of the query ``depth`` levels out (correlation)."""

    depth: int
    index: int
    name: str = dataclasses.field(default="", compare=False)
    dtype: DataType = dataclasses.field(default=DataType.ANY, compare=False)
    table: str | None = dataclasses.field(default=None, compare=False)

    def to_sql(self) -> str:
        name = quote_identifier(self.name) if self.name else f"#{self.index}"
        prefix = f"{quote_identifier(self.table)}." if self.table else ""
        return f"{prefix}{name}"


@dataclasses.dataclass(frozen=True)
class SubqueryExpr(Expr):
    """A planned subquery.

    ``kind`` is ``scalar``, ``exists`` or ``in``; ``operand`` is the left side
    of ``IN``.  ``correlated`` subqueries reference enclosing rows and are
    re-evaluated per row; others are evaluated once and cached.  ``sql`` is
    the original text used for display.
    """

    kind: str
    plan: Any
    operand: Expr | None = None
    negated: bool = False
    correlated: bool = False
    sql: str = dataclasses.field(default="", compare=False)

    @property
    def precedence(self) -> int:
        return _PREDICATE_PRECEDENCE if self.kind == "in" else _ATOM_PRECEDENCE

    def to_sql(self) -> str:
        body = f"({self.sql or 'subquery'})"
        if self.kind == "exists":
            return ("NOT " if self.negated else "") + "EXISTS " + body
        if self.kind == "in":
            assert self.operand is not None
            return f"{_wrap(self.operand, 5)} {'NOT IN' if self.negated else 'IN'} {body}"
        return body


@dataclasses.dataclass(frozen=True)
class AggregateCall(Node):
    """An aggregate computed by an ``Aggregate`` plan node.

    ``name`` is the accumulator name in the aggregate registry (``count_all``
    for ``COUNT(*)``); ``options`` are constructor arguments taken from
    constant extra arguments such as the separator of ``string_agg``.
    """

    name: str
    args: tuple[Expr, ...] = ()
    distinct: bool = False
    options: tuple[tuple[str, Any], ...] = ()
    display: str = dataclasses.field(default="", compare=False)

    def to_sql(self) -> str:
        if self.display:
            return self.display
        inner = ", ".join(a.to_sql() for a in self.args) or "*"
        return f"{self.name}({'DISTINCT ' if self.distinct else ''}{inner})"


@dataclasses.dataclass(frozen=True)
class WindowCall(Node):
    """A window function evaluated by a ``Window`` plan node."""

    name: str
    args: tuple[Expr, ...]
    partition_by: tuple[Expr, ...] = ()
    order_by: tuple[SortItem, ...] = ()
    aggregate: str | None = None

    def to_sql(self) -> str:
        spec = WindowSpec(self.partition_by, self.order_by).to_sql()
        args = ", ".join(a.to_sql() for a in self.args)
        return f"{self.name}({args}) OVER ({spec})"


# ---------------------------------------------------------------------------
# Tree utilities
# ---------------------------------------------------------------------------


def transform(node: N, fn: Callable[[Node], Node]) -> N:
    """Rebuild ``node`` bottom-up, replacing every node by ``fn(node)``.

    Unchanged subtrees are shared, so the cost is proportional to the size of
    the tree.  Subquery plans are opaque and left untouched.
    """
    changes: dict[str, Any] = {}
    for field in dataclasses.fields(node):
        if field.name == "pos":
            continue
        value = getattr(node, field.name)
        if isinstance(value, Node):
            new_value: Any = transform(value, fn)
            if new_value is not value:
                changes[field.name] = new_value
        elif isinstance(value, tuple) and any(isinstance(v, Node) for v in value):
            new_items = tuple(transform(v, fn) if isinstance(v, Node) else v for v in value)
            if any(a is not b for a, b in zip(new_items, value)):
                changes[field.name] = new_items
    if changes:
        node = dataclasses.replace(node, **changes)
    return fn(node)  # type: ignore[return-value]


def conjuncts(expr: Expr | None) -> list[Expr]:
    """Split a predicate on top-level ``AND`` operators."""
    if expr is None:
        return []
    if isinstance(expr, BinaryOp) and expr.op == "AND":
        return conjuncts(expr.left) + conjuncts(expr.right)
    return [expr]


def conjunction(parts: list[Expr]) -> Expr | None:
    """Combine predicates with ``AND``; ``None`` for an empty list."""
    result: Expr | None = None
    for part in parts:
        result = part if result is None else BinaryOp("AND", result, part)
    return result


def input_indices(expr: Node) -> set[int]:
    """Input positions referenced by ``expr`` (subquery plans excluded)."""
    return {node.index for node in expr.walk() if isinstance(node, InputRef)}


def remap_inputs(expr: N, mapping: dict[int, int] | Callable[[int], int]) -> N:
    """Rewrite every :class:`InputRef` index through ``mapping``."""
    lookup = mapping.__getitem__ if isinstance(mapping, dict) else mapping

    def step(node: Node) -> Node:
        if isinstance(node, InputRef):
            new_index = lookup(node.index)
            if new_index != node.index:
                return dataclasses.replace(node, index=new_index)
        return node

    return transform(expr, step)


def shift_inputs(expr: N, offset: int) -> N:
    """Add ``offset`` to every input position referenced by ``expr``."""
    return remap_inputs(expr, lambda index: index + offset) if offset else expr
