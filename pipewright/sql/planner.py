"""Translation of parsed queries into logical plans.

The planner resolves tables through a :class:`Catalog`, binds expressions
and assembles a ``SELECT`` in logical evaluation order: FROM/JOIN, WHERE,
GROUP BY, HAVING, window functions, ORDER BY, select list, DISTINCT and
LIMIT.  Sorting before the final projection lets ``ORDER BY`` use columns
that are not selected; with ``SELECT DISTINCT`` the sort keys must be
selected and sorting happens after duplicate elimination.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence

from ..core.errors import QueryError
from ..core.schema import Schema
from ..core.types import DataType, type_of
from .ast import (
    BinaryOp,
    ColumnRef,
    Expr,
    FunctionCall,
    InputRef,
    Literal,
    Node,
    OuterRef,
    Parameter,
    SortItem,
    Star,
    SubqueryExpr,
    conjunction,
    shift_inputs,
)
from .binder import Binder, GroupedBinder, contains_aggregate, window_calls
from .compiler import evaluate_constant
from .executor import ExecutionContext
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
from .scope import Scope, ScopeColumn
from .sqltypes import common_type, infer_type
from .statements import (
    CommonTableExpr,
    FromItem,
    JoinRef,
    Query,
    QueryBody,
    Select,
    SetOperation as SetOperationStmt,
    SubqueryRef,
    TableRef,
    Values as ValuesStmt,
)

__all__ = ["Catalog", "Planner"]


class Catalog(Protocol):
    """Source of table schemas for planning."""

    def resolve_table(self, name: str) -> tuple[str, Schema]:
        """Return the canonical table name and its schema, or raise QueryError."""


class Planner:
    """Plan queries against a catalog with optional parameter values.

    ``params`` is a mapping for ``:name`` parameters or a sequence for
    positional ``?`` parameters.  ``sql`` is the source text, used to point
    error messages at the offending position.
    """

    def __init__(self, catalog: Catalog, *, sql: str | None = None, params: Any = None) -> None:
        self.catalog = catalog
        self.sql = sql
        self.params = params
        self._cte_frames: list[dict[str, CommonTableExpr]] = []

    def error(self, message: str, node: Any = None) -> QueryError:
        position = getattr(node, "pos", None)
        return QueryError(message, source=self.sql, position=position if position != -1 else None)

    # -- helpers used by binders ---------------------------------------------------

    def parameter(self, node: Parameter) -> Literal:
        """Substitute a parameter by its value."""
        params = self.params
        if node.name is not None:
            if not isinstance(params, Mapping):
                raise self.error(f"named parameter :{node.name} needs parameters given as a mapping", node)
            if node.name not in params:
                raise self.error(f"no value supplied for parameter :{node.name}", node)
            value = params[node.name]
        else:
            if params is None or isinstance(params, (Mapping, str, bytes)):
                raise self.error("positional parameter ? needs parameters given as a sequence", node)
            assert node.index is not None
            if node.index >= len(params):
                raise self.error(f"no value supplied for positional parameter {node.index + 1}", node)
            value = params[node.index]
        return Literal(value, type_of(value), pos=node.pos)

    def evaluate_constant(self, expr: Expr, what: str) -> Any:
        """Evaluate a bound expression that must not reference any column."""
        for node in expr.walk():
            if isinstance(node, (InputRef, OuterRef)) or (isinstance(node, SubqueryExpr) and node.correlated):
                raise self.error(f"{what} must be a constant expression", expr)
        return evaluate_constant(expr, ExecutionContext())

    def bind(self, expr: Expr, scope: Scope, clause: str) -> Expr:
        """Bind a scalar expression (no aggregates or window functions)."""
        return Binder(self, scope, clause=clause).bind(expr)

    # -- queries -----------------------------------------------------------------------

    def plan_query(self, query: Query | QueryBody, outer: Scope | None = None) -> PlanNode:
        """Plan a query or query body; ``outer`` is the scope of an enclosing query."""
        if not isinstance(query, Query):
            return self._plan_body(query, outer, ())
        pushed = False
        if query.ctes:
            self._cte_frames.append({})
            pushed = True
        try:
            for cte in query.ctes:
                self._cte_frames[-1][cte.name.lower()] = cte
            plan = self._plan_body(query.body, outer, query.order_by)
            if query.limit is not None or query.offset is not None:
                limit = self._limit_value(query.limit, "LIMIT", outer)
                offset = self._limit_value(query.offset, "OFFSET", outer) or 0
                plan = Limit(plan, limit, offset)
            return plan
        finally:
            if pushed:
                self._cte_frames.pop()

    def _limit_value(self, expr: Expr | None, clause: str, outer: Scope | None) -> int | None:
        if expr is None:
            return None
        bound = self.bind(expr, Scope([], outer, source=self.sql), clause)
        value = self.evaluate_constant(bound, clause)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or value < 0:
            raise self.error(f"{clause} must be a non-negative integer, got {value!r}", expr)
        return int(value)

    def _plan_body(self, body: QueryBody, outer: Scope | None, order_by: Sequence[SortItem]) -> PlanNode:
        if isinstance(body, Select):
            return self._plan_select(body, outer, order_by)
        if isinstance(body, ValuesStmt):
            plan: PlanNode = self._plan_values(body, outer)
        elif isinstance(body, SetOperationStmt):
            plan = self._plan_set_operation(body, outer)
        elif isinstance(body, Query):
            plan = self.plan_query(body, outer)
        else:
            raise self.error(f"cannot plan {type(body).__name__}", body)
        if order_by:
            plan = self._sort_output(plan, order_by, outer)
        return plan

    def _plan_values(self, values: ValuesStmt, outer: Scope | None) -> Values:
        binder = Binder(self, Scope([], outer, source=self.sql), clause="VALUES")
        rows = tuple(tuple(binder.bind(e) for e in row) for row in values.rows)
        width = len(rows[0]) if rows else 0
        columns = []
        for index in range(width):
            dtype = common_type([infer_type(row[index]) for row in rows])
            columns.append(PlanColumn(f"column{index + 1}", DataType.ANY if dtype is DataType.NULL else dtype))
        return Values(rows, tuple(columns))

    def _plan_set_operation(self, node: SetOperationStmt, outer: Scope | None) -> PlanNode:
        left = self.plan_query(node.left, outer)
        right = self.plan_query(node.right, outer)
        if left.width != right.width:
            raise self.error(
                f"each {node.op.upper()} query must have the same number of columns ({left.width} vs {right.width})",
                node,
            )
        return SetOperation(left, right, node.op, node.all)

    def _sort_output(self, plan: PlanNode, order_by: Sequence[SortItem], outer: Scope | None) -> PlanNode:
        """ORDER BY over the output of a set operation, VALUES or nested query."""
        scope = Scope([ScopeColumn(c.name, None, c.dtype) for c in plan.columns], outer, source=self.sql)
        binder = Binder(self, scope, clause="ORDER BY")
        keys = []
        for item in order_by:
            ordinal = self._ordinal(item.expr, plan.width, "ORDER BY")
            expr = scope.ref(ordinal) if ordinal is not None else binder.bind(item.expr)
            keys.append(SortItem(expr, item.descending, item.nulls_first, pos=item.pos))
        return Sort(plan, tuple(keys))

    def _ordinal(self, expr: Expr, width: int, clause: str) -> int | None:
        if isinstance(expr, Literal) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
            if not 1 <= expr.value <= width:
                raise self.error(f"{clause} position {expr.value} is not in the select list", expr)
            return expr.value - 1
        return None

    # -- FROM clause ------------------------------------------------------------------------

    def _find_cte(self, name: str) -> tuple[CommonTableExpr, int] | None:
        key = name.lower()
        for depth in range(len(self._cte_frames) - 1, -1, -1):
            frame = self._cte_frames[depth]
            if key in frame:
                return frame[key], depth
        return None

    def _plan_from(self, item: FromItem, outer: Scope | None) -> tuple[PlanNode, Scope]:
        if isinstance(item, TableRef):
            return self._plan_table(item)
        if isinstance(item, SubqueryRef):
            plan = self.plan_query(item.query, outer)
            return plan, self._derived_scope(plan, item.alias, item.column_aliases, item)
        if isinstance(item, JoinRef):
            return self._plan_join(item, outer)
        raise self.error(f"unsupported FROM item {type(item).__name__}", item)

    def _derived_scope(self, plan: PlanNode, alias: str | None, aliases: Sequence[str], node: Any) -> Scope:
        names = [c.name for c in plan.columns]
        if len(aliases) > len(names):
            raise self.error(f"{alias or 'subquery'} has {len(names)} column(s) but {len(aliases)} alias(es) were given", node)
        names[: len(aliases)] = aliases
        return Scope(
            [ScopeColumn(name, alias, c.dtype) for name, c in zip(names, plan.columns)],
            None,
            source=self.sql,
        )

    def _plan_table(self, ref: TableRef) -> tuple[PlanNode, Scope]:
        found = self._find_cte(ref.name)
        qualifier = ref.alias or ref.name
        if found is not None:
            cte, depth = found
            saved = self._cte_frames
            # A CTE sees the CTEs defined before it, not those of the referencing query.
            frames = [dict(f) for f in saved[: depth + 1]]
            names = list(frames[-1])
            frames[-1] = {k: frames[-1][k] for k in names[: names.index(cte.name.lower())]}
            self._cte_frames = frames
            try:
                plan = self.plan_query(cte.query, None)
            finally:
                self._cte_frames = saved
            return plan, self._derived_scope(plan, qualifier, cte.columns, ref)
        try:
            real_name, schema = self.catalog.resolve_table(ref.name)
        except QueryError as exc:
            raise QueryError(exc.message, source=self.sql, position=ref.pos) from None
        columns = tuple(PlanColumn(f.name, f.dtype, qualifier) for f in schema)
        scope = Scope([ScopeColumn(f.name, qualifier, f.dtype) for f in schema], None, source=self.sql)
        return Scan(real_name, columns, ref.alias), scope
