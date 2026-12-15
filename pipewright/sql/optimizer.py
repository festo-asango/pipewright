"""Rule-based rewriting of logical plans.

:func:`optimize` applies three passes that preserve the plan's output:

1. **Constant folding** evaluates deterministic constant sub-expressions,
   simplifies ``AND``/``OR`` with constant sides and drops filters that
   are always TRUE (always-FALSE ones become an empty ``Values`` node).
2. **Predicate pushdown** moves filter conjuncts through projections,
   sorts, ``DISTINCT`` and group keys, and into join inputs or conditions;
   outer joins only accept predicates on their preserved side.
3. **Projection pruning** narrows scans and drops unused columns,
   aggregates and window functions.

Expressions with subqueries or non-deterministic functions are never folded
or moved, and operators evaluating correlated subqueries keep their input
layout because the subquery plans address it by position.
"""

from __future__ import annotations

import dataclasses
from typing import Callable, Iterable

from ..core.errors import QueryError
from ..core.types import DataType, type_of
from .ast import (
    Between,
    BinaryOp,
    Case,
    Cast,
    Expr,
    FunctionCall,
    InList,
    InputRef,
    IsNull,
    Like,
    Literal,
    Node,
    SubqueryExpr,
    UnaryOp,
    WhenClause,
    conjunction,
    conjuncts,
    input_indices,
    remap_inputs,
    shift_inputs,
    transform,
)
from .compiler import evaluate_constant
from .executor import ExecutionContext
from .functions import is_volatile
from .plan import (
    Aggregate,
    Distinct,
    Filter,
    Join,
    Limit,
    PlanNode,
    Project,
    Scan,
    SetOperation,
    Sort,
    Values,
    Window,
    map_expressions,
)
from .sqltypes import infer_type

__all__ = ["fold_constants", "optimize", "prune_columns", "push_down_predicates"]

_FOLDABLE = (UnaryOp, BinaryOp, FunctionCall, Case, Cast, InList, Between, Like, IsNull)


def optimize(plan: PlanNode) -> PlanNode:
    """Run every optimization pass over ``plan`` and its subqueries."""
    plan = _rewrite(plan, lambda node: map_expressions(node, _optimize_subqueries))
    plan = fold_constants(plan)
    plan = push_down_predicates(plan)
    return prune_columns(plan)


def _rewrite(plan: PlanNode, fn: Callable[[PlanNode], PlanNode]) -> PlanNode:
    """Apply ``fn`` bottom-up to every operator."""
    inputs = plan.inputs()
    if inputs:
        rebuilt = tuple(_rewrite(child, fn) for child in inputs)
        if any(a is not b for a, b in zip(rebuilt, inputs)):
            plan = plan.with_inputs(*rebuilt)
    return fn(plan)


def _optimize_subqueries(expr: Node) -> Node:
    def step(node: Node) -> Node:
        if isinstance(node, SubqueryExpr):
            return dataclasses.replace(node, plan=optimize(node.plan))
        return node

    return transform(expr, step)


# -- constant folding ---------------------------------------------------------


def _is_bool(expr: Expr) -> bool:
    return infer_type(expr) is DataType.BOOL


def _simplify_logic(node: BinaryOp) -> Node:
    left, right = node.left, node.right
    for constant, other in ((left, right), (right, left)):
        if not isinstance(constant, Literal) or not isinstance(constant.value, bool):
            continue
        if node.op == "AND":
            if constant.value is False:
                return Literal(False, DataType.BOOL, pos=node.pos)
            if _is_bool(other):
                return other
        else:
            if constant.value is True:
                return Literal(True, DataType.BOOL, pos=node.pos)
            if _is_bool(other):
                return other
    return node


def fold_expression(expr: Node) -> Node:
    """Fold the constant parts of one expression."""

    def step(node: Node) -> Node:
        if isinstance(node, BinaryOp) and node.op in ("AND", "OR"):
            simplified = _simplify_logic(node)
            if simplified is not node:
                return simplified
        if not isinstance(node, _FOLDABLE):
            return node
        if not all(isinstance(child, (Literal, WhenClause)) for child in node.walk() if child is not node):
            return node
        if is_volatile(node):
            return node
        try:
            value = evaluate_constant(node, ExecutionContext())
        except QueryError:
            # Leave the error to run time: the expression may never be evaluated.
            return node
        dtype = infer_type(node)
        if value is None:
            dtype = DataType.NULL
        elif dtype is DataType.ANY:
            dtype = type_of(value)
        return Literal(value, dtype, pos=node.pos)

    return transform(expr, step)


def _fold_node(node: PlanNode) -> PlanNode:
    node = map_expressions(node, fold_expression)
    if isinstance(node, Filter) and isinstance(node.predicate, Literal):
        if node.predicate.value is True:
            return node.input
        if node.predicate.value is None or node.predicate.value is False:
            return Values((), node.input.columns)
    if isinstance(node, Join) and isinstance(node.condition, Literal) and node.condition.value is True:
        return dataclasses.replace(node, condition=None, kind="cross" if node.kind == "inner" else node.kind)
    return node


def fold_constants(plan: PlanNode) -> PlanNode:
    """Constant-fold every expression of ``plan``."""
    return _rewrite(plan, _fold_node)


# -- predicate pushdown -------------------------------------------------------------


def push_down_predicates(plan: PlanNode) -> PlanNode:
    """Move filter conjuncts towards the leaves of the plan."""
    return _push(plan, [])


def _wrap(node: PlanNode, predicates: list[Expr]) -> PlanNode:
    condition = conjunction(predicates)
    return node if condition is None else Filter(node, condition)


def _split_movable(predicates: Iterable[Expr]) -> tuple[list[Expr], list[Expr]]:
    movable, fixed = [], []
    for predicate in predicates:
        (fixed if is_volatile(predicate) else movable).append(predicate)
    return movable, fixed


def _substitute(predicate: Expr, exprs: tuple[Expr, ...]) -> Expr:
    def step(node: Node) -> Node:
        return exprs[node.index] if isinstance(node, InputRef) else node

    return transform(predicate, step)


def _push(node: PlanNode, predicates: list[Expr]) -> PlanNode:
    if isinstance(node, Filter):
        return _push(node.input, predicates + conjuncts(node.predicate))
    if isinstance(node, Join):
        return _push_join(node, predicates)
    movable, fixed = _split_movable(predicates)
    if isinstance(node, Project):
        down, stay = [], list(fixed)
        for predicate in movable:
            rewritten = _substitute(predicate, node.exprs)
            if is_volatile(rewritten):
                stay.append(predicate)
            else:
                down.append(rewritten)
        return _wrap(dataclasses.replace(node, input=_push(node.input, down)), stay)
    if isinstance(node, (Sort, Distinct)):
        return _wrap(node.with_inputs(_push(node.inputs()[0], movable)), fixed)
    if isinstance(node, Aggregate):
        keys = len(node.group_by)
        down, stay = [], list(fixed)
        for predicate in movable:
            indices = input_indices(predicate)
            if indices and all(i < keys for i in indices):
                down.append(_substitute(predicate, node.group_by))
            else:
                stay.append(predicate)
        return _wrap(dataclasses.replace(node, input=_push(node.input, down)), stay)
    children = node.inputs()
    if children:
        node = node.with_inputs(*(_push(child, []) for child in children))
    return _wrap(node, predicates)


def _side(expr: Expr, left_width: int) -> str:
    indices = input_indices(expr)
    if all(i < left_width for i in indices):
        return "left"
    if all(i >= left_width for i in indices):
        return "right"
    return "both"


def _push_join(node: Join, predicates: list[Expr]) -> PlanNode:
    width = node.left.width
    kind = node.kind
    to_left: list[Expr] = []
    to_right: list[Expr] = []
    on: list[Expr] = []
    above: list[Expr] = []
    for predicate in predicates:
        side = "fixed" if is_volatile(predicate) else _side(predicate, width)
        if kind in ("inner", "cross"):
            if side == "left":
                to_left.append(predicate)
            elif side == "right":
                to_right.append(shift_inputs(predicate, -width))
            elif side == "both":
                on.append(predicate)
            else:
                above.append(predicate)
        elif side == "left" and kind == "left":
            to_left.append(predicate)
        elif side == "right" and kind == "right":
            to_right.append(shift_inputs(predicate, -width))
        else:
            above.append(predicate)
    for part in conjuncts(node.condition):
        side = "fixed" if is_volatile(part) else _side(part, width)
        if kind == "inner" and side == "left":
            to_left.append(part)
        elif kind == "inner" and side == "right":
            to_right.append(shift_inputs(part, -width))
        elif kind == "left" and side == "right":
            to_right.append(shift_inputs(part, -width))
        elif kind == "right" and side == "left":
            to_left.append(part)
        else:
            on.append(part)
    condition = conjunction(on)
    new_kind = "inner" if kind == "cross" and condition is not None else kind
    joined = Join(_push(node.left, to_left), _push(node.right, to_right), new_kind, condition)
    return _wrap(joined, above)


# -- projection pruning ---------------------------------------------------------------


def prune_columns(plan: PlanNode) -> PlanNode:
    """Drop columns that no operator above needs."""
    pruned, _ = _prune(plan, set(range(plan.width)))
    return pruned


def _correlated(exprs: Iterable[Node]) -> bool:
    return any(isinstance(n, SubqueryExpr) and n.correlated for e in exprs for n in e.walk())


def _refs(exprs: Iterable[Node]) -> set[int]:
    out: set[int] = set()
    for expr in exprs:
        out |= input_indices(expr)
    return out


def _prune(node: PlanNode, required: set[int]) -> tuple[PlanNode, dict[int, int]]:
    """Prune ``node`` so it produces at least ``required``; return the index mapping."""
    if isinstance(node, Scan):
        keep = sorted(required)
        base = node.projection if node.projection is not None else tuple(range(len(node.source_columns)))
        projection = tuple(base[i] for i in keep)
        return dataclasses.replace(node, projection=projection), {old: new for new, old in enumerate(keep)}
    if isinstance(node, Values):
        keep = sorted(required)
        rows = tuple(tuple(row[i] for i in keep) for row in node.rows)
        output = tuple(node.output[i] for i in keep)
        return Values(rows, output), {old: new for new, old in enumerate(keep)}
    if isinstance(node, Filter):
        need = set(range(node.input.width)) if _correlated([node.predicate]) else required | input_indices(node.predicate)
        child, mapping = _prune(node.input, need)
        return Filter(child, remap_inputs(node.predicate, mapping)), mapping
    if isinstance(node, Project):
        keep = sorted(required)
        exprs = [node.exprs[i] for i in keep]
        need = set(range(node.input.width)) if _correlated(exprs) else _refs(exprs)
        child, mapping = _prune(node.input, need)
        project = Project(child, tuple(remap_inputs(e, mapping) for e in exprs), tuple(node.names[i] for i in keep))
        return project, {old: new for new, old in enumerate(keep)}
    if isinstance(node, Join):
        width = node.left.width
        condition = [node.condition] if node.condition is not None else []
        if _correlated(condition):
            need = set(range(node.width))
        else:
            need = required | _refs(condition)
        left, left_map = _prune(node.left, {i for i in need if i < width})
        right, right_map = _prune(node.right, {i - width for i in need if i >= width})
        mapping = dict(left_map)
        mapping.update({width + old: left.width + new for old, new in right_map.items()})
        new_condition = remap_inputs(node.condition, mapping) if node.condition is not None else None
        return Join(left, right, node.kind, new_condition), mapping
    if isinstance(node, Aggregate):
        keys = len(node.group_by)
        kept = [j for j in range(len(node.aggregates)) if keys + j in required]
        calls = [node.aggregates[j] for j in kept]
        exprs = list(node.group_by) + calls
        need = set(range(node.input.width)) if _correlated(exprs) else _refs(exprs)
        child, child_map = _prune(node.input, need)
        aggregate = Aggregate(
            child,
            tuple(remap_inputs(e, child_map) for e in node.group_by),
            tuple(remap_inputs(c, child_map) for c in calls),
        )
        mapping = {i: i for i in range(keys)}
        mapping.update({keys + old: keys + new for new, old in enumerate(kept)})
        return aggregate, mapping
    if isinstance(node, Window):
        width = node.input.width
        kept = [k for k in range(len(node.functions)) if width + k in required]
        calls = [node.functions[k] for k in kept]
        need = set(range(width)) if _correlated(calls) else {i for i in required if i < width} | _refs(calls)
        child, child_map = _prune(node.input, need)
        window = Window(child, tuple(remap_inputs(c, child_map) for c in calls))
        mapping = dict(child_map)
        mapping.update({width + old: child.width + new for new, old in enumerate(kept)})
        if not kept:
            return child, mapping
        return window, mapping
    if isinstance(node, Sort):
        need = set(range(node.input.width)) if _correlated(node.keys) else required | _refs(node.keys)
        child, mapping = _prune(node.input, need)
        return Sort(child, tuple(remap_inputs(k, mapping) for k in node.keys)), mapping
    if isinstance(node, Limit):
        child, mapping = _prune(node.input, required)
        return dataclasses.replace(node, input=child), mapping
    if isinstance(node, (Distinct, SetOperation)):
        children = [_prune(child, set(range(child.width)))[0] for child in node.inputs()]
        return node.with_inputs(*children), {i: i for i in range(node.width)}
    raise QueryError(f"cannot optimize plan node {type(node).__name__}")
