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


class ScanOp(Operator):
    def __init__(self, plan: Scan, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.names = [c.name for c in plan.columns]

    def rows(self) -> list[Row]:
        self.ctx.check_cancelled()
        assert isinstance(self.plan, Scan)
        table = self.ctx.table(self.plan.table)
        names = self.names
        source = table.rows
        if not names:
            return [()] * len(source)
        try:
            if len(names) == 1:
                name = names[0]
                return [(row[name],) for row in source]
            getter = operator.itemgetter(*names)
            return [getter(row) for row in source]
        except KeyError as exc:
            raise QueryError(f"table {self.plan.table!r} has no column {exc.args[0]!r}") from None


class ValuesOp(Operator):
    def __init__(self, plan: Values, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.compiled = [[self.compile(e) for e in row] for row in plan.rows]

    def rows(self) -> list[Row]:
        return [tuple(fn(()) for fn in row) for row in self.compiled]


class FilterOp(Operator):
    def __init__(self, plan: Filter, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.child = build_operator(plan.input, ctx)
        self.predicate = compile_predicate(plan.predicate, ctx)

    def rows(self) -> list[Row]:
        predicate = self.predicate
        return [row for row in self.child.rows() if predicate(row)]


class ProjectOp(Operator):
    def __init__(self, plan: Project, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.child = build_operator(plan.input, ctx)
        self.indices: list[int] | None = None
        if all(isinstance(e, InputRef) for e in plan.exprs):
            self.indices = [e.index for e in plan.exprs]  # type: ignore[attr-defined]
        self.fns = [self.compile(e) for e in plan.exprs]

    def rows(self) -> list[Row]:
        source = self.child.rows()
        if self.indices is not None:
            indices = self.indices
            return [tuple(row[i] for i in indices) for row in source]
        fns = self.fns
        return [tuple(fn(row) for fn in fns) for row in source]


class JoinOp(Operator):
    def __init__(self, plan: Join, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.left = build_operator(plan.left, ctx)
        self.right = build_operator(plan.right, ctx)
        self.left_width = plan.left.width
        self.right_width = plan.right.width
        self.kind = "inner" if plan.kind == "cross" else plan.kind
        keys, residual = split_join_condition(plan.condition, self.left_width)
        self.left_keys = [self.compile(left) for left, _ in keys]
        self.right_keys = [self.compile(right) for _, right in keys]
        residual_expr = conjunction(residual)
        self.residual = compile_predicate(residual_expr, ctx) if residual_expr is not None else None

    def rows(self) -> list[Row]:
        left_rows = self.left.rows()
        right_rows = self.right.rows()
        self.ctx.check_cancelled()
        if self.left_keys:
            left_fns, right_fns = self.left_keys, self.right_keys
            return hash_join(
                left_rows,
                right_rows,
                lambda row: tuple(fn(row) for fn in left_fns),
                lambda row: tuple(fn(row) for fn in right_fns),
                self.residual,
                self.kind,
                self.left_width,
                self.right_width,
            )
        return nested_loop_join(left_rows, right_rows, self.residual, self.kind, self.left_width, self.right_width)


class AggregateOp(Operator):
    def __init__(self, plan: Aggregate, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.child = build_operator(plan.input, ctx)
        self.keys = [self.compile(e) for e in plan.group_by]
        self.specs = []
        for call in plan.aggregates:
            arg = self.compile(call.args[0]) if call.args else None
            self.specs.append((call, arg, dict(call.options)))
        # Instantiate once up front so invalid options fail even on empty input.
        self._new_state()

    def _new_state(self) -> tuple[list[Accumulator], list[set[Any] | None]]:
        accumulators = [make_accumulator(call.name, **options) for call, _, options in self.specs]
        seen: list[set[Any] | None] = [set() if call.distinct else None for call, _, _ in self.specs]
        return accumulators, seen

    def rows(self) -> list[Row]:
        groups: dict[tuple[Any, ...], tuple[Row, list[Accumulator], list[set[Any] | None]]] = {}
        keys = self.keys
        for row in self.child.rows():
            values = tuple(key(row) for key in keys)
            group_key = tuple(hashable(v) for v in values)
            state = groups.get(group_key)
            if state is None:
                state = groups[group_key] = (values, *self._new_state())
            _, accumulators, seen = state
            for (call, arg, _), accumulator, distinct in zip(self.specs, accumulators, seen):
                value = arg(row) if arg is not None else True
                if distinct is not None:
                    if is_null(value):
                        continue
                    marker = hashable(value)
                    if marker in distinct:
                        continue
                    distinct.add(marker)
                try:
                    accumulator.add(value)
                except (TypeError, ValueError, ArithmeticError) as exc:
                    raise QueryError(f"cannot compute {call.to_sql()} over value {value!r}: {exc}") from None
        if not groups and not keys:
            groups[()] = ((), *self._new_state())
        out = []
        for values, accumulators, _ in groups.values():
            out.append(values + tuple(acc.result() for acc in accumulators))
        return out


class WindowOp(Operator):
    def __init__(self, plan: Window, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.child = build_operator(plan.input, ctx)
        self.evaluators = [WindowEvaluator(call, ctx) for call in plan.functions]

    def rows(self) -> list[Row]:
        source = self.child.rows()
        if not self.evaluators:
            return source
        columns = [evaluator.evaluate(source) for evaluator in self.evaluators]
        return [row + tuple(column[i] for column in columns) for i, row in enumerate(source)]


class SortOp(Operator):
    def __init__(self, plan: Sort, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.child = build_operator(plan.input, ctx)
        self.keys = [self.compile(item.expr) for item in plan.keys]
        self.directions = [(item.descending, item.effective_nulls_first) for item in plan.keys]

    def rows(self) -> list[Row]:
        return sort_rows(self.child.rows(), self.keys, self.directions)


class LimitOp(Operator):
    def __init__(self, plan: Limit, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.child = build_operator(plan.input, ctx)

    def rows(self) -> list[Row]:
        assert isinstance(self.plan, Limit)
        start = self.plan.offset
        stop = None if self.plan.limit is None else start + self.plan.limit
        return self.child.rows()[start:stop]


def _row_key(row: Row) -> tuple[Any, ...]:
    return tuple(hashable(v) for v in row)


def _distinct(rows: list[Row]) -> list[Row]:
    seen: set[tuple[Any, ...]] = set()
    out = []
    for row in rows:
        key = _row_key(row)
        if key not in seen:
            seen.add(key)
            out.append(row)
    return out


class DistinctOp(Operator):
    def __init__(self, plan: Distinct, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.child = build_operator(plan.input, ctx)

    def rows(self) -> list[Row]:
        return _distinct(self.child.rows())


class SetOperationOp(Operator):
    def __init__(self, plan: SetOperation, ctx: ExecutionContext) -> None:
        super().__init__(plan, ctx)
        self.left = build_operator(plan.left, ctx)
        self.right = build_operator(plan.right, ctx)

    def rows(self) -> list[Row]:
        assert isinstance(self.plan, SetOperation)
        op, keep_all = self.plan.op, self.plan.all
        left = self.left.rows()
        right = self.right.rows()
        if op == "union":
            combined = left + right
            return combined if keep_all else _distinct(combined)
        # INTERSECT keeps left rows found on the right, EXCEPT the others; with
        # ALL every right row cancels at most one left row.
        right_counts = Counter(_row_key(row) for row in right)
        out = []
        for row in left if keep_all else _distinct(left):
            key = _row_key(row)
            found = right_counts[key] > 0
            if found and keep_all:
                right_counts[key] -= 1
            if found == (op == "intersect"):
                out.append(row)
        return out


def build_operator(plan: PlanNode, ctx: ExecutionContext) -> Operator:
    """Create the physical operator tree for ``plan``."""
    factory = _OPERATORS.get(type(plan))
    if factory is None:
        raise QueryError(f"no executor for plan node {type(plan).__name__}")
    return factory(plan, ctx)


_OPERATORS: dict[type, Callable[[Any, ExecutionContext], Operator]] = {
    Scan: ScanOp,
    Values: ValuesOp,
    Filter: FilterOp,
    Project: ProjectOp,
    Join: JoinOp,
    Aggregate: AggregateOp,
    Window: WindowOp,
    Sort: SortOp,
    Limit: LimitOp,
    Distinct: DistinctOp,
    SetOperation: SetOperationOp,
}


def execute_plan(plan: PlanNode, ctx: ExecutionContext) -> list[Row]:
    """Run ``plan`` and return its rows."""
    return build_operator(plan, ctx).rows()


def unique_names(names: list[str]) -> list[str]:
    """Make column names unique by suffixing repeats with ``_2``, ``_3`` ..."""
    taken: set[str] = set()
    out = []
    for name in names:
        candidate, count = name, 1
        while candidate in taken:
            count += 1
            candidate = f"{name}_{count}"
        taken.add(candidate)
        out.append(candidate)
    return out


def rows_to_table(columns: tuple[PlanColumn, ...], rows: list[Row]) -> Table:
    """Convert result tuples into a :class:`Table` with a usable schema.

    Statically known column types are kept; columns typed ``ANY`` are
    inferred from their values.
    """
    names = unique_names([c.name for c in columns])
    fields = []
    for position, (name, column) in enumerate(zip(names, columns)):
        dtype = column.dtype
        if dtype in (DataType.ANY, DataType.NULL):
            dtype = infer_type(row[position] for row in rows)
            if dtype is DataType.NULL:
                dtype = DataType.ANY
        fields.append(Field(name, dtype))
    data = [dict(zip(names, row)) for row in rows]
    return Table(Schema(fields), data, validate=False)
