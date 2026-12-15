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
