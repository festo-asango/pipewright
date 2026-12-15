"""Binding of parsed expressions to plan positions.

:class:`Binder` resolves column names to input positions, substitutes
parameters, validates function calls and plans subqueries.
:class:`GroupedBinder` binds expressions evaluated after grouping: parts
equal to a ``GROUP BY`` expression become group key references, aggregate
calls become references to aggregate results and any other column is an
error.  Window calls map to the columns appended by the ``Window`` node.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import TYPE_CHECKING, Any, Sequence

from ..core.errors import QueryError
from ..core.registry import AGGREGATES
from ..core.types import DataType
from .ast import (
    AggregateCall,
    ColumnRef,
    Exists,
    Expr,
    FunctionCall,
    InputRef,
    InSubquery,
    Literal,
    Node,
    OuterRef,
    Parameter,
    ScalarSubquery,
    SortItem,
    Star,
    SubqueryExpr,
    WindowCall,
    input_indices,
)
from .functions import BUILTINS, lookup_function, unknown_function_error
from .plan import is_correlated
from .scope import Scope
from .sqltypes import infer_type

if TYPE_CHECKING:
    from .planner import Planner

__all__ = ["Binder", "GroupedBinder", "RANKING_FUNCTIONS", "VALUE_FUNCTIONS", "is_aggregate_name", "window_calls"]

#: Window functions computed from row positions only.
RANKING_FUNCTIONS = frozenset({"row_number", "rank", "dense_rank"})
#: Window functions returning a value from another row of the partition.
VALUE_FUNCTIONS = frozenset({"lag", "lead", "first_value", "last_value"})


def is_aggregate_name(name: str) -> bool:
    """True if ``name`` denotes an aggregate rather than a scalar function."""
    return name not in BUILTINS and name in AGGREGATES


def _is_aggregate_call(node: Node) -> bool:
    return isinstance(node, FunctionCall) and node.window is None and is_aggregate_name(node.name)


def _needs_grouped_binding(node: Node) -> bool:
    for sub in node.walk():
        if isinstance(sub, (ScalarSubquery, Exists, InSubquery)):
            return True
        if isinstance(sub, FunctionCall) and (sub.window is not None or is_aggregate_name(sub.name)):
            return True
    return False


def contains_aggregate(node: Node) -> bool:
    """True if ``node`` calls an aggregate outside of any window function."""
    if _is_aggregate_call(node):
        return True
    if isinstance(node, FunctionCall) and node.window is not None:
        return any(contains_aggregate(arg) for arg in node.args) or any(
            contains_aggregate(child) for child in node.window.children()
        )
    return any(contains_aggregate(child) for child in node.children())


def window_calls(nodes: Sequence[Node]) -> list[FunctionCall]:
    """Distinct window function calls in ``nodes`` (outermost only)."""
    found: list[FunctionCall] = []

    def visit(node: Node) -> None:
        if isinstance(node, FunctionCall) and node.window is not None:
            if node not in found:
                found.append(node)
            return
        for child in node.children():
            visit(child)

    for node in nodes:
        visit(node)
    return found


class Binder:
    """Bind expressions against one scope."""

    def __init__(
        self,
        planner: "Planner",
        scope: Scope,
        *,
        clause: str = "this clause",
        window_map: Sequence[tuple[FunctionCall, int, DataType]] = (),
    ) -> None:
        self.planner = planner
        self.scope = scope
        self.clause = clause
        self.window_map = list(window_map)

    def error(self, message: str, node: Node | None = None) -> QueryError:
        return QueryError(message, source=self.planner.sql, position=node.pos if node is not None else None)

    def bind(self, node: Node) -> Any:
        """Return the bound form of ``node``."""
        if isinstance(node, (Literal, InputRef, OuterRef)):
            return node
        method = getattr(self, "_bind_" + type(node).__name__, None)
        if method is None:
            return self._bind_children(node)
        return method(node)

    def _bind_children(self, node: Node) -> Node:
        changes: dict[str, Any] = {}
        for field in dataclasses.fields(node):
            if field.name == "pos":
                continue
            value = getattr(node, field.name)
            if isinstance(value, Node):
                changes[field.name] = self.bind(value)
            elif isinstance(value, tuple) and value and all(isinstance(v, Node) for v in value):
                changes[field.name] = tuple(self.bind(v) for v in value)
        return dataclasses.replace(node, **changes) if changes else node

    # -- leaves -----------------------------------------------------------------

    def _bind_Parameter(self, node: Parameter) -> Expr:
        return self.planner.parameter(node)

    def _bind_ColumnRef(self, node: ColumnRef) -> Expr:
        return self.scope.resolve(node)

    def _bind_Star(self, node: Star) -> Expr:
        raise self.error("'*' is only allowed in a select list or COUNT(*)", node)

    # -- functions ----------------------------------------------------------------

    def _bind_FunctionCall(self, node: FunctionCall) -> Expr:
        if node.window is not None:
            return self._window_ref(node)
        if is_aggregate_name(node.name):
            return self._aggregate_ref(node)
        if node.name in RANKING_FUNCTIONS or node.name in VALUE_FUNCTIONS:
            raise self.error(f"window function {node.name}() requires an OVER clause", node)
        function = lookup_function(node.name)
        if function is None:
            raise unknown_function_error(node.name, list(AGGREGATES.names()), source=self.planner.sql, position=node.pos)
        if node.star or node.distinct:
            feature = "*" if node.star else "DISTINCT"
            raise self.error(f"{feature} is only allowed in aggregate function calls, not in {node.name}()", node)
        function.check_arity(len(node.args), source=self.planner.sql, position=node.pos)
        return FunctionCall(node.name, tuple(self.bind(arg) for arg in node.args), pos=node.pos)

    def _aggregate_ref(self, node: FunctionCall) -> Expr:
        raise self.error(f"aggregate function {node.name}() is not allowed in {self.clause}", node)

    def _window_ref(self, node: FunctionCall) -> Expr:
        for call, index, dtype in self.window_map:
            if call == node:
                return InputRef(index, node.to_sql(), dtype, derived=True)
        raise self.error(f"window function {node.name}() is not allowed in {self.clause}", node)

    # -- subqueries -----------------------------------------------------------------

    def _plan_subquery(self, query: Any, node: Node, kind: str) -> tuple[Any, bool]:
        plan = self.planner.plan_query(query, self.scope)
        if kind != "exists" and plan.width != 1:
            raise self.error(f"subquery used as {'a value' if kind == 'scalar' else 'an IN list'} must return one column, not {plan.width}", node)
        return plan, is_correlated(plan)

    def _bind_ScalarSubquery(self, node: ScalarSubquery) -> Expr:
        plan, correlated = self._plan_subquery(node.query, node, "scalar")
        return SubqueryExpr("scalar", plan, correlated=correlated, sql=node.query.to_sql(), pos=node.pos)

    def _bind_Exists(self, node: Exists) -> Expr:
        plan, correlated = self._plan_subquery(node.query, node, "exists")
        return SubqueryExpr("exists", plan, negated=node.negated, correlated=correlated, sql=node.query.to_sql(), pos=node.pos)

    def _bind_InSubquery(self, node: InSubquery) -> Expr:
        operand = self.bind(node.operand)
        plan, correlated = self._plan_subquery(node.query, node, "in")
        return SubqueryExpr("in", plan, operand, node.negated, correlated, sql=node.query.to_sql(), pos=node.pos)

    # -- window functions -----------------------------------------------------------

    def bind_window_call(self, node: FunctionCall) -> WindowCall:
        """Bind a window function call; its arguments use this binder's scope."""
        assert node.window is not None
        spec = node.window
        name = node.name
        if node.distinct:
            raise self.error(f"DISTINCT is not supported in window function {name}()", node)
        partition = tuple(self.bind(e) for e in spec.partition_by)
        order = tuple(SortItem(self.bind(s.expr), s.descending, s.nulls_first, pos=s.pos) for s in spec.order_by)
        aggregate: str | None = None
        if name in RANKING_FUNCTIONS:
            if node.args or node.star:
                raise self.error(f"window function {name}() takes no arguments", node)
            args = ()
        elif name in VALUE_FUNCTIONS:
            limits = (1, 3) if name in ("lag", "lead") else (1, 1)
            if not limits[0] <= len(node.args) <= limits[1] or node.star:
                raise self.error(f"window function {name}() takes {limits[0]} to {limits[1]} argument(s)", node)
            bound = [self.bind(node.args[0])]
            if len(node.args) > 1:
                bound.append(self._constant_arg(node.args[1], f"{name}() offset"))
            if len(node.args) > 2:
                bound.append(self.bind(node.args[2]))
            args = tuple(bound)
        elif is_aggregate_name(name):
            if node.star:
                if name != "count":
                    raise self.error(f"{name}(*) is not valid; only COUNT accepts *", node)
                aggregate, args = "count_all", ()
            else:
                if len(node.args) != 1:
                    raise self.error(f"aggregate window function {name}() takes exactly one argument", node)
                aggregate, args = AGGREGATES.canonical_name(name), (self.bind(node.args[0]),)
        else:
            raise self.error(f"{name}() is not a window function", node)
        return WindowCall(name, args, partition, order, aggregate, pos=node.pos)
