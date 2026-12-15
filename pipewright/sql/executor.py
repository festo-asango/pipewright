"""Execution of logical plans over in-memory tables.

:func:`build_operator` turns each plan node into an :class:`Operator` whose
expressions are compiled once; :meth:`Operator.rows` produces the node's
rows as a list of tuples and may be called repeatedly (correlated
subqueries re-run their operator tree for every outer row).

Joins use a hash join when the condition contains equality keys between the
two sides and a nested-loop join otherwise.  Grouping uses the accumulators
registered in :data:`pipewright.core.registry.AGGREGATES`.
"""

from __future__ import annotations

import abc
import operator
from collections import Counter
from typing import Any, Callable, Mapping

from ..core.aggregates import Accumulator, make_accumulator
from ..core.errors import QueryError
from ..core.schema import Field, Schema
from ..core.table import Table, hashable
from ..core.types import DataType, infer_type, is_null
from .ast import InputRef, conjunction
from .compiler import Compiled, compile_expr, compile_predicate
from .joins import hash_join, nested_loop_join, split_join_condition
from .plan import (
    Aggregate,
    Distinct,
    Filter,
    Join,
    Limit,
    PlanColumn,
    PlanNode,
    Project,
    Scan,
    SetOperation,
    Sort,
    Values,
    Window,
)
from .values import sort_rows
from .windows import WindowEvaluator

__all__ = ["ExecutionContext", "Operator", "build_operator", "execute_plan", "rows_to_table"]

Row = tuple[Any, ...]


class ExecutionContext:
    """State shared by the operators of one query execution.

    ``tables`` maps the real table names used by :class:`Scan` nodes to
    tables; ``outer`` is the stack of enclosing rows for correlated
    subqueries; ``run_context`` (a :class:`~pipewright.core.RunContext`)
    enables cooperative cancellation.
    """

    def __init__(self, tables: Mapping[str, Table] | None = None, *, run_context: Any = None) -> None:
        self.tables = tables or {}
        self.outer: list[Row] = []
        self.run_context = run_context

    def table(self, name: str) -> Table:
        try:
            return self.tables[name]
        except KeyError:
            raise QueryError(f"table {name!r} disappeared while the query was running") from None

    def prepare(self, plan: PlanNode) -> Callable[[], list[Row]]:
        """Build the operator tree for ``plan`` and return its row producer."""
        return build_operator(plan, self).rows

    def check_cancelled(self) -> None:
        if self.run_context is not None:
            self.run_context.check_cancelled()


class Operator(abc.ABC):
    """Physical counterpart of a plan node."""

    def __init__(self, plan: PlanNode, ctx: ExecutionContext) -> None:
        self.plan = plan
        self.ctx = ctx

    def compile(self, expr: Any) -> Compiled:
        return compile_expr(expr, self.ctx)

    @abc.abstractmethod
    def rows(self) -> list[Row]:
        """Produce all output rows."""
