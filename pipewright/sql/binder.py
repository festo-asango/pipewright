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
