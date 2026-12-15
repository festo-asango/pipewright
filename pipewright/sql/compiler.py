"""Compilation of bound expressions into Python closures.

:func:`compile_expr` turns a bound expression tree into a function of one
input row (a tuple).  Compilation happens once per operator, so per-row
evaluation only pays for the closures themselves.  ``CASE``, ``AND`` and
``OR`` evaluate lazily so that a guarded branch such as
``CASE WHEN x <> 0 THEN 1 / x END`` never evaluates the unguarded side.

Subqueries are compiled through :meth:`ExecutionContext.prepare`; correlated
ones push the current row on :attr:`ExecutionContext.outer` while they run,
uncorrelated ones run once and are cached.
"""

from __future__ import annotations

import operator
from typing import TYPE_CHECKING, Any, Callable

from ..core.errors import QueryError
from ..core.types import is_null
from .ast import (
    Between,
    BinaryOp,
    Case,
    Cast,
    FunctionCall,
    InList,
    InputRef,
    IsNull,
    Like,
    Literal,
    Node,
    OuterRef,
    SubqueryExpr,
    UnaryOp,
)
from .functions import lookup_function
from .values import (
    arithmetic,
    cast_value,
    compare,
    comparison,
    concat,
    equals,
    like,
    logical_and,
    logical_not,
    negate,
    truth,
)

if TYPE_CHECKING:
    from .executor import ExecutionContext

__all__ = ["Compiled", "compile_expr", "compile_predicate", "evaluate_constant"]

Row = tuple[Any, ...]
Compiled = Callable[[Row], Any]


def compile_expr(expr: Node, ctx: "ExecutionContext") -> Compiled:
    """Compile ``expr`` for evaluation against rows of its input."""
    handler = _HANDLERS.get(type(expr))
    if handler is None:
        raise QueryError(f"cannot evaluate {type(expr).__name__} expression {expr.to_sql()}")
    return handler(expr, ctx)


def compile_predicate(expr: Node, ctx: "ExecutionContext") -> Callable[[Row], bool]:
    """Compile a condition that keeps a row only when it evaluates to TRUE."""
    fn = compile_expr(expr, ctx)

    def predicate(row: Row) -> bool:
        value = fn(row)
        return value is True or (value is not None and value is not False and truth(value) is True)

    return predicate


def evaluate_constant(expr: Node, ctx: "ExecutionContext") -> Any:
    """Evaluate an expression that references no input columns."""
    return compile_expr(expr, ctx)(())


def _literal(expr: Literal, ctx: "ExecutionContext") -> Compiled:
    value = expr.value
    return lambda row: value


def _input_ref(expr: InputRef, ctx: "ExecutionContext") -> Compiled:
    return operator.itemgetter(expr.index)


def _outer_ref(expr: OuterRef, ctx: "ExecutionContext") -> Compiled:
    depth, index, outer = expr.depth, expr.index, ctx.outer

    def lookup(row: Row) -> Any:
        if len(outer) < depth:
            raise QueryError(f"outer reference {expr.to_sql()} evaluated outside its query")
        return outer[-depth][index]

    return lookup


def _unary(expr: UnaryOp, ctx: "ExecutionContext") -> Compiled:
    operand = compile_expr(expr.operand, ctx)
    if expr.op == "NOT":
        return lambda row: logical_not(operand(row))
    if expr.op == "-":
        return lambda row: negate(operand(row))
    return operand


def _binary(expr: BinaryOp, ctx: "ExecutionContext") -> Compiled:
    left = compile_expr(expr.left, ctx)
    right = compile_expr(expr.right, ctx)
    op = expr.op
    if op == "AND":
        def and_(row: Row) -> bool | None:
            a = truth(left(row))
            if a is False:
                return False
            b = truth(right(row))
            if b is False:
                return False
            return None if a is None or b is None else True
        return and_
    if op == "OR":
        def or_(row: Row) -> bool | None:
            a = truth(left(row))
            if a is True:
                return True
            b = truth(right(row))
            if b is True:
                return True
            return None if a is None or b is None else False
        return or_
    if op == "||":
        return lambda row: concat(left(row), right(row))
    if op in ("+", "-", "*", "/", "%"):
        return lambda row: arithmetic(op, left(row), right(row))
    test = comparison(op)
    return lambda row: test(left(row), right(row))


def _function(expr: FunctionCall, ctx: "ExecutionContext") -> Compiled:
    function = lookup_function(expr.name)
    if function is None:
        raise QueryError(f"unknown function {expr.name}()", position=expr.pos)
    args = [compile_expr(a, ctx) for a in expr.args]
    name = expr.name

    def call(row: Row) -> Any:
        values = [a(row) for a in args]
        try:
            return function.invoke(values)
        except QueryError:
            raise
        except (TypeError, ValueError, ArithmeticError, AttributeError, KeyError, IndexError) as exc:
            raise QueryError(f"{name}() failed for arguments {values!r}: {exc}") from None

    return call


def _case(expr: Case, ctx: "ExecutionContext") -> Compiled:
    arms = [(compile_expr(w.condition, ctx), compile_expr(w.result, ctx)) for w in expr.whens]
    default = compile_expr(expr.default, ctx) if expr.default is not None else (lambda row: None)
    if expr.operand is not None:
        operand = compile_expr(expr.operand, ctx)

        def simple(row: Row) -> Any:
            value = operand(row)
            for condition, result in arms:
                if equals(value, condition(row)) is True:
                    return result(row)
            return default(row)

        return simple

    def searched(row: Row) -> Any:
        for condition, result in arms:
            if truth(condition(row)) is True:
                return result(row)
        return default(row)

    return searched


def _cast(expr: Cast, ctx: "ExecutionContext") -> Compiled:
    operand = compile_expr(expr.operand, ctx)
    dtype = expr.dtype
    return lambda row: cast_value(operand(row), dtype)


def _membership(value: Any, candidates: Any, negated: bool) -> bool | None:
    """SQL ``IN``: TRUE if found, NULL if not found but NULLs were compared."""
    if is_null(value):
        return None
    saw_null = False
    for candidate in candidates:
        result = equals(value, candidate)
        if result is True:
            return not negated
        if result is None:
            saw_null = True
    if saw_null:
        return None
    return negated


def _in_list(expr: InList, ctx: "ExecutionContext") -> Compiled:
    operand = compile_expr(expr.operand, ctx)
    negated = expr.negated
    items = [compile_expr(item, ctx) for item in expr.items]
    return lambda row: _membership(operand(row), (item(row) for item in items), negated)


def _between(expr: Between, ctx: "ExecutionContext") -> Compiled:
    operand = compile_expr(expr.operand, ctx)
    low = compile_expr(expr.low, ctx)
    high = compile_expr(expr.high, ctx)
    negated = expr.negated

    def between(row: Row) -> bool | None:
        value = operand(row)
        lower = compare(value, low(row))
        upper = compare(value, high(row))
        result = logical_and(None if lower is None else lower >= 0, None if upper is None else upper <= 0)
        return result if result is None or not negated else not result

    return between


def _like(expr: Like, ctx: "ExecutionContext") -> Compiled:
    operand = compile_expr(expr.operand, ctx)
    pattern = compile_expr(expr.pattern, ctx)
    escape = compile_expr(expr.escape, ctx) if expr.escape is not None else (lambda row: "\\")
    ci = expr.case_insensitive
    negated = expr.negated

    def match(row: Row) -> bool | None:
        escape_char = escape(row)
        result = like(operand(row), pattern(row), None if escape_char == "" else escape_char, ci)
        return result if result is None or not negated else not result

    return match


def _is_null(expr: IsNull, ctx: "ExecutionContext") -> Compiled:
    operand = compile_expr(expr.operand, ctx)
    negated = expr.negated
    return lambda row: is_null(operand(row)) != negated


def _subquery(expr: SubqueryExpr, ctx: "ExecutionContext") -> Compiled:
    run = ctx.prepare(expr.plan)
    outer = ctx.outer
    cache: list[list[Row]] = []

    def rows_for(row: Row) -> list[Row]:
        if not expr.correlated:
            if not cache:
                cache.append(run())
            return cache[0]
        outer.append(row)
        try:
            return run()
        finally:
            outer.pop()

    if expr.kind == "exists":
        negated = expr.negated
        return lambda row: bool(rows_for(row)) != negated
    if expr.kind == "scalar":
        def scalar(row: Row) -> Any:
            rows = rows_for(row)
            if not rows:
                return None
            if len(rows) > 1:
                raise QueryError(f"subquery used as an expression returned {len(rows)} rows: ({expr.sql})")
            return rows[0][0]
        return scalar
    assert expr.operand is not None
    operand = compile_expr(expr.operand, ctx)
    negated = expr.negated
    return lambda row: _membership(operand(row), (r[0] for r in rows_for(row)), negated)


_HANDLERS: dict[type, Callable[[Any, "ExecutionContext"], Compiled]] = {
    Literal: _literal,
    InputRef: _input_ref,
    OuterRef: _outer_ref,
    UnaryOp: _unary,
    BinaryOp: _binary,
    FunctionCall: _function,
    Case: _case,
    Cast: _cast,
    InList: _in_list,
    Between: _between,
    Like: _like,
    IsNull: _is_null,
    SubqueryExpr: _subquery,
}
