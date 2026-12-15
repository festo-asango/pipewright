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
