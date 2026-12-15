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

    def _using_column(self, scope: Scope, name: str, side: str, node: JoinRef) -> tuple[Expr, int | None]:
        """The expression for USING column ``name`` and its position if it is a plain column."""
        for exact in (True, False):
            merged = [key for key in scope.using if (key == name if exact else key.lower() == name.lower())]
            if len(merged) == 1:
                return scope.using[merged[0]], None
            matches = [
                i for i, c in enumerate(scope.columns)
                if not c.hidden and (c.name == name if exact else c.name.lower() == name.lower())
            ]
            if len(matches) == 1:
                return scope.ref(matches[0]), matches[0]
            if len(matches) > 1:
                raise self.error(f"column {name!r} in USING clause is ambiguous in the {side} table", node)
        raise self.error(f"column {name!r} specified in USING clause does not exist in the {side} table", node)

    def _plan_join(self, join: JoinRef, outer: Scope | None) -> tuple[PlanNode, Scope]:
        left_plan, left_scope = self._plan_from(join.left, outer)
        right_plan, right_scope = self._plan_from(join.right, outer)
        width = left_scope.width
        kind = join.kind
        if join.using:
            conditions: list[Expr] = []
            hidden: list[int] = []
            merged: dict[str, Expr] = {}
            for name in join.using:
                left_ref, li = self._using_column(left_scope, name, "left", join)
                right_ref, ri = self._using_column(right_scope, name, "right", join)
                right_ref = shift_inputs(right_ref, width)
                conditions.append(BinaryOp("=", left_ref, right_ref))
                if kind == "right":
                    merged[name] = right_ref
                elif kind == "full":
                    merged[name] = FunctionCall("coalesce", (left_ref, right_ref))
                else:
                    merged[name] = left_ref
                hidden.extend(i for i in (li, None if ri is None else width + ri) if i is not None)
            scope = Scope.merge(left_scope, right_scope, outer, hidden=hidden)
            for name in merged:
                scope.using.pop(name, None)
            # Merged columns come first in "SELECT *", as in standard SQL.
            scope.using = {**merged, **scope.using}
            return Join(left_plan, right_plan, kind, conjunction(conditions)), scope
        scope = Scope.merge(left_scope, right_scope, outer)
        condition = None
        if join.condition is not None:
            condition = self.bind(join.condition, scope, "JOIN conditions")
        return Join(left_plan, right_plan, kind, condition), scope

    # -- SELECT -------------------------------------------------------------------------------

    def _plan_select(self, select: Select, outer: Scope | None, order_by: Sequence[SortItem]) -> PlanNode:
        if select.from_ is not None:
            plan, from_scope = self._plan_from(select.from_, outer)
            from_scope = from_scope.with_parent(outer)
        else:
            plan, from_scope = Values(((),), ()), Scope([], outer, source=self.sql)
        from_binder = Binder(self, from_scope, clause="WHERE")
        if select.where is not None:
            plan = Filter(plan, from_binder.bind(select.where))

        items = self._expand_stars(select, from_scope)
        grouped = bool(select.group_by) or select.having is not None or any(
            contains_aggregate(expr) for expr, _ in items
        ) or any(contains_aggregate(item.expr) for item in order_by)

        base_binder: Binder = Binder(self, from_scope, clause="this clause")
        grouped_binder: GroupedBinder | None = None
        having: Expr | None = None
        if grouped:
            group_exprs = self._group_exprs(select, items, from_scope)
            post_scope = self._post_scope(group_exprs, from_scope)
            grouped_binder = GroupedBinder(self, Binder(self, from_scope, clause="GROUP BY"), group_exprs, post_scope, clause="HAVING")
            having = grouped_binder.bind(select.having) if select.having is not None else None
            grouped_binder.collect_aggregates([expr for expr, _ in items] + [item.expr for item in order_by])
            base_binder = grouped_binder
        windows = window_calls([expr for expr, _ in items] + [item.expr for item in order_by])
        window_nodes = []
        if windows:
            base_binder.clause = "window function arguments"
            window_nodes = [base_binder.bind_window_call(call) for call in windows]
        if grouped_binder is not None:
            base_width = len(grouped_binder.group_exprs) + len(grouped_binder.aggregates)
        else:
            base_width = from_scope.width

        window_map = [(call, base_width + k, infer_type(node)) for k, (call, node) in enumerate(zip(windows, window_nodes))]
        base_binder.window_map = window_map
        base_binder.clause = "the select list"
        bound_items = [(base_binder.bind(expr), name) for expr, name in items]
        base_binder.clause = "ORDER BY"
        sort_keys = self._order_keys(order_by, items, bound_items, base_binder, select.distinct)

        if grouped_binder is not None:
            plan = Aggregate(plan, tuple(grouped_binder.group_exprs), tuple(grouped_binder.aggregates))
            if having is not None:
                plan = Filter(plan, having)
        if window_nodes:
            plan = Window(plan, tuple(window_nodes))
        if sort_keys and not select.distinct:
            plan = Sort(plan, tuple(sort_keys))
        plan = Project(plan, tuple(expr for expr, _ in bound_items), tuple(name for _, name in bound_items))
        if select.distinct:
            plan = Distinct(plan)
            if sort_keys:
                plan = Sort(plan, tuple(sort_keys))
        return plan

    def _expand_stars(self, select: Select, scope: Scope) -> list[tuple[Expr, str]]:
        items: list[tuple[Expr, str]] = []
        for item in select.items:
            expr = item.expr
            if isinstance(expr, Star):
                if item.alias is not None:
                    raise self.error("'*' cannot have an alias", item)
                expanded = scope.star(expr.qualifier, position=expr.pos)
                if not expanded and select.from_ is None:
                    raise self.error("SELECT * requires a FROM clause", item)
                items.extend(expanded)
                continue
            items.append((expr, item.alias or self._default_name(expr)))
        return items

    @staticmethod
    def _default_name(expr: Expr) -> str:
        if isinstance(expr, ColumnRef):
            return expr.name
        return expr.to_sql()

    def _group_exprs(self, select: Select, items: list[tuple[Expr, str]], scope: Scope) -> list[Expr]:
        binder = Binder(self, scope, clause="GROUP BY")
        out: list[Expr] = []
        for expr in select.group_by:
            ordinal = self._ordinal(expr, len(items), "GROUP BY")
            target: Node = expr
            if ordinal is not None:
                target = items[ordinal][0]
            elif isinstance(expr, ColumnRef) and len(expr.parts) == 1:
                try:
                    scope.resolve(expr)
                except QueryError:
                    aliased = [e for e, name in items if name == expr.name]
                    if len(aliased) != 1:
                        raise
                    target = aliased[0]
            if contains_aggregate(target):
                raise self.error("aggregate functions are not allowed in GROUP BY", expr)
            if window_calls([target]):
                raise self.error("window functions are not allowed in GROUP BY", expr)
            bound = binder.bind(target)
            if bound not in out:
                out.append(bound)
        return out

    def _post_scope(self, group_exprs: list[Expr], from_scope: Scope) -> Scope:
        """Scope seen by subqueries evaluated after grouping: the group keys."""
        columns = []
        for expr in group_exprs:
            if isinstance(expr, InputRef):
                columns.append(ScopeColumn(expr.name, expr.table, expr.dtype))
            else:
                columns.append(ScopeColumn(expr.to_sql(), None, infer_type(expr), hidden=True))
        return Scope(columns, from_scope.parent, source=self.sql)

    def _order_keys(
        self,
        order_by: Sequence[SortItem],
        items: list[tuple[Expr, str]],
        bound_items: list[tuple[Expr, str]],
        binder: Binder,
        distinct: bool,
    ) -> list[SortItem]:
        keys = []
        for item in order_by:
            expr = item.expr
            position = self._ordinal(expr, len(items), "ORDER BY")
            if position is None and isinstance(expr, ColumnRef) and len(expr.parts) == 1:
                position = self._output_position(expr, bound_items)
            if position is not None:
                bound = bound_items[position][0]
            else:
                bound = binder.bind(expr)
                matches = [i for i, (candidate, _) in enumerate(bound_items) if candidate == bound]
                position = matches[0] if matches else None
            if distinct:
                if position is None:
                    raise self.error("for SELECT DISTINCT, ORDER BY expressions must appear in the select list", expr)
                name = bound_items[position][1]
                bound = InputRef(position, name, infer_type(bound_items[position][0]))
            keys.append(SortItem(bound, item.descending, item.nulls_first, pos=item.pos))
        return keys

    def _output_position(self, ref: ColumnRef, bound_items: list[tuple[Expr, str]]) -> int | None:
        """Select-list position whose output name is ``ref`` (aliases win over inputs)."""
        for exact in (True, False):
            named = [
                i for i, (_, name) in enumerate(bound_items)
                if (name == ref.name if exact else name.lower() == ref.name.lower())
            ]
            if not named:
                continue
            first = bound_items[named[0]][0]
            if any(bound_items[i][0] != first for i in named[1:]):
                raise self.error(f"ORDER BY {ref.name!r} is ambiguous", ref)
            return named[0]
        return None
