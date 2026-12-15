"""Logical query plan.

A plan is a tree of immutable :class:`PlanNode` dataclasses.  Each node
produces rows as tuples described by :attr:`PlanNode.columns`; expressions
inside a node are bound, i.e. they address input positions through
:class:`~pipewright.sql.ast.InputRef`.  ``Join`` outputs the left columns
followed by the right ones, ``Aggregate`` the group keys followed by the
aggregate results and ``Window`` its input followed by one column per
window function.  The generic helpers :meth:`PlanNode.inputs`,
:meth:`PlanNode.with_inputs` and :func:`map_expressions` let the optimizer
and the explainer treat every node uniformly.
"""

from __future__ import annotations

import abc
import dataclasses
from typing import Any, Callable, Iterator

from ..core.types import DataType
from .ast import AggregateCall, Expr, InputRef, Node, OuterRef, SortItem, SubqueryExpr, WindowCall
from .joins import split_join_condition
from .lexer import quote_identifier
from .sqltypes import common_type, infer_type



@dataclasses.dataclass(frozen=True)
class PlanColumn:
    """Description of one output position of a plan node."""

    name: str
    dtype: DataType = DataType.ANY
    table: str | None = None

    def qualified(self) -> str:
        name = quote_identifier(self.name)
        return f"{quote_identifier(self.table)}.{name}" if self.table else name


@dataclasses.dataclass(frozen=True)
class PlanNode(abc.ABC):
    """Base class of logical plan operators."""

    @property
    @abc.abstractmethod
    def columns(self) -> tuple[PlanColumn, ...]:
        """Output columns, one per tuple position."""

    @property
    def width(self) -> int:
        return len(self.columns)

    @abc.abstractmethod
    def describe(self) -> str:
        """One-line description used by EXPLAIN."""

    def inputs(self) -> tuple["PlanNode", ...]:
        return tuple(getattr(self, f.name) for f in dataclasses.fields(self) if isinstance(getattr(self, f.name), PlanNode))

    def with_inputs(self, *inputs: "PlanNode") -> "PlanNode":
        names = [f.name for f in dataclasses.fields(self) if isinstance(getattr(self, f.name), PlanNode)]
        if len(names) != len(inputs):
            raise ValueError(f"{type(self).__name__} takes {len(names)} input(s), got {len(inputs)}")
        return dataclasses.replace(self, **dict(zip(names, inputs)))

    def expressions(self) -> Iterator[Node]:
        """Top-level expression nodes held by this operator."""
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if isinstance(value, Node):
                yield value
            elif isinstance(value, tuple):
                for item in value:
                    if isinstance(item, Node):
                        yield item
                    elif isinstance(item, tuple):
                        yield from (v for v in item if isinstance(v, Node))


def _exprs(items: tuple[Node, ...]) -> str:
    return ", ".join(item.to_sql() for item in items)


@dataclasses.dataclass(frozen=True)
class Scan(PlanNode):
    """Read a table; ``projection`` lists the source positions to keep."""

    table: str
    source_columns: tuple[PlanColumn, ...]
    alias: str | None = None
    projection: tuple[int, ...] | None = None

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        if self.projection is None:
            return self.source_columns
        return tuple(self.source_columns[i] for i in self.projection)

    def describe(self) -> str:
        name = quote_identifier(self.table)
        if self.alias and self.alias != self.table:
            name += f" AS {quote_identifier(self.alias)}"
        return f"Scan {name} [{', '.join(quote_identifier(c.name) for c in self.columns)}]"


@dataclasses.dataclass(frozen=True)
class Values(PlanNode):
    """Literal rows; every row has one expression per column."""

    rows: tuple[tuple[Expr, ...], ...]
    output: tuple[PlanColumn, ...]

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        return self.output

    def describe(self) -> str:
        names = ", ".join(quote_identifier(c.name) for c in self.output)
        return f"Values {len(self.rows)} row(s) [{names}]"


@dataclasses.dataclass(frozen=True)
class Filter(PlanNode):
    """Keep the rows for which ``predicate`` evaluates to TRUE."""

    input: PlanNode
    predicate: Expr

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        return self.input.columns

    def describe(self) -> str:
        return f"Filter {self.predicate.to_sql()}"


@dataclasses.dataclass(frozen=True)
class Project(PlanNode):
    """Compute one output column per expression."""

    input: PlanNode
    exprs: tuple[Expr, ...]
    names: tuple[str, ...]

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        out = []
        for expr, name in zip(self.exprs, self.names):
            table = expr.table if isinstance(expr, (InputRef, OuterRef)) and expr.name == name else None
            out.append(PlanColumn(name, infer_type(expr), table))
        return tuple(out)

    def describe(self) -> str:
        parts = []
        for expr, name in zip(self.exprs, self.names):
            text = expr.to_sql()
            parts.append(text if text == quote_identifier(name) or text.endswith("." + quote_identifier(name)) else f"{text} AS {quote_identifier(name)}")
        return f"Project [{', '.join(parts)}]"


@dataclasses.dataclass(frozen=True)
class Join(PlanNode):
    """Join two inputs; ``kind`` is inner, left, right, full or cross."""

    left: PlanNode
    right: PlanNode
    kind: str
    condition: Expr | None = None

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        return self.left.columns + self.right.columns

    def describe(self) -> str:
        if self.condition is None:
            return "NestedLoopJoin cross" if self.kind in ("inner", "cross") else f"NestedLoopJoin {self.kind}"
        keys, _ = split_join_condition(self.condition, self.left.width)
        strategy = "HashJoin" if keys else "NestedLoopJoin"
        return f"{strategy} {self.kind} on {self.condition.to_sql()}"


@dataclasses.dataclass(frozen=True)
class Aggregate(PlanNode):
    """Group rows and compute aggregates; output is keys then aggregates."""

    input: PlanNode
    group_by: tuple[Expr, ...]
    aggregates: tuple[AggregateCall, ...]

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        out = []
        for expr in self.group_by:
            name = getattr(expr, "name", None) or expr.to_sql()
            out.append(PlanColumn(name, infer_type(expr), getattr(expr, "table", None)))
        for call in self.aggregates:
            out.append(PlanColumn(call.to_sql(), infer_type(call)))
        return tuple(out)

    def describe(self) -> str:
        text = "Aggregate"
        if self.group_by:
            text += f" group by [{_exprs(self.group_by)}]"
        if self.aggregates:
            text += f" compute [{_exprs(self.aggregates)}]"
        return text


@dataclasses.dataclass(frozen=True)
class Window(PlanNode):
    """Append one column per window function to the input columns."""

    input: PlanNode
    functions: tuple[WindowCall, ...]

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        return self.input.columns + tuple(PlanColumn(call.to_sql(), infer_type(call)) for call in self.functions)

    def describe(self) -> str:
        return f"Window [{_exprs(self.functions)}]"


@dataclasses.dataclass(frozen=True)
class Sort(PlanNode):
    """Order the input rows (stable)."""

    input: PlanNode
    keys: tuple[SortItem, ...]

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        return self.input.columns

    def describe(self) -> str:
        return f"Sort [{_exprs(self.keys)}]"


@dataclasses.dataclass(frozen=True)
class Limit(PlanNode):
    """Skip ``offset`` rows, then keep at most ``limit`` rows."""

    input: PlanNode
    limit: int | None
    offset: int = 0

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        return self.input.columns

    def describe(self) -> str:
        parts = []
        if self.limit is not None:
            parts.append(f"limit {self.limit}")
        if self.offset:
            parts.append(f"offset {self.offset}")
        return "Limit " + " ".join(parts)


@dataclasses.dataclass(frozen=True)
class Distinct(PlanNode):
    """Remove duplicate rows, keeping the first occurrence."""

    input: PlanNode

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        return self.input.columns

    def describe(self) -> str:
        return "Distinct"


@dataclasses.dataclass(frozen=True)
class SetOperation(PlanNode):
    """``union``, ``intersect`` or ``except`` of two inputs of equal width."""

    left: PlanNode
    right: PlanNode
    op: str
    all: bool = False

    @property
    def columns(self) -> tuple[PlanColumn, ...]:
        return tuple(
            PlanColumn(a.name, _set_type(a.dtype, b.dtype)) for a, b in zip(self.left.columns, self.right.columns)
        )

    def describe(self) -> str:
        return f"{self.op.capitalize()}{' All' if self.all else ''}"


def _set_type(a: DataType, b: DataType) -> DataType:
    result = common_type([a, b])
    return DataType.ANY if result is DataType.NULL else result


def walk_plan(plan: PlanNode) -> Iterator[PlanNode]:
    """Pre-order traversal of the operators of ``plan`` (not subquery plans)."""
    yield plan
    for child in plan.inputs():
        yield from walk_plan(child)


def _map_value(value: Any, fn: Callable[[Node], Node]) -> Any:
    if isinstance(value, Node):
        return fn(value)
    if isinstance(value, tuple):
        return tuple(_map_value(v, fn) for v in value)
    return value


def map_expressions(node: PlanNode, fn: Callable[[Node], Node]) -> PlanNode:
    """Return ``node`` with ``fn`` applied to each top-level expression."""
    changes = {}
    for field in dataclasses.fields(node):
        value = getattr(node, field.name)
        if isinstance(value, PlanNode):
            continue
        mapped = _map_value(value, fn)
        if any(a is not b for a, b in zip(_flatten(mapped), _flatten(value))):
            changes[field.name] = mapped
    return dataclasses.replace(node, **changes) if changes else node


def _flatten(value: Any) -> list[Any]:
    if isinstance(value, tuple):
        out: list[Any] = []
        for item in value:
            out.extend(_flatten(item))
        return out
    return [value]


def max_escape_depth(plan: PlanNode, level: int = 0) -> int:
    """How far ``plan``'s outer references reach beyond its own level.

    A result above zero means the plan reads rows of enclosing queries and
    must be re-evaluated for each of them.
    """
    deepest = 0
    for node in walk_plan(plan):
        for expr in node.expressions():
            for sub in expr.walk():
                if isinstance(sub, OuterRef):
                    deepest = max(deepest, sub.depth - level)
                elif isinstance(sub, SubqueryExpr):
                    deepest = max(deepest, max_escape_depth(sub.plan, level + 1))
    return deepest


def is_correlated(plan: PlanNode) -> bool:
    """True when ``plan`` references columns of an enclosing query."""
    return max_escape_depth(plan) > 0
