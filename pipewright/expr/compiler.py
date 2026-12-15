"""Compile expression trees into nested Python closures.

The compiled form is the fast path used by
:func:`pipewright.expr.compile_expr`: each node becomes a closure that calls
its children's closures directly, so evaluating a row involves no tree
walking or method dispatch.  Constant sub-trees, ``in`` lists of literals and
constant ``like``/regex patterns get specialised closures.

The compiled closures follow exactly the same rules as
:class:`~pipewright.expr.evaluator.Evaluator` (both delegate value semantics
to :mod:`pipewright.expr.runtime`): same results, same errors, same
short-circuiting.
"""

from __future__ import annotations

import functools
import math
import re
from typing import Any, Callable, Mapping

from ..core.errors import ExpressionError
from . import runtime
from .diagnostics import locate, make_error
from .functions import resolve
from .nodes import (
    Between,
    BinaryOp,
    BoolOp,
    Call,
    Case,
    Cast,
    Column,
    Comparison,
    Index,
    InList,
    IsBool,
    IsDistinct,
    IsNull,
    Like,
    ListExpr,
    Literal,
    Member,
    Node,
    Not,
    Parameter,
    RegexMatch,
    Unary,
)

Row = Mapping[str, Any]
RowFn = Callable[[Row], Any]
_FAST_IN_TYPES = (str, int, float, bool)


class Compiler:
    """Turns a tree into a ``row -> value`` callable."""

    def __init__(self, source: str | None = None) -> None:
        self.source = source
        self._dispatch: dict[type, Callable[[Any], RowFn]] = {
            Literal: self._literal,
            Column: self._column,
            Parameter: lambda node: self._failing(node, f"parameter ${node.name} has no value"),
            Unary: self._unary,
            Not: self._not,
            BoolOp: self._bool_op,
            BinaryOp: self._binary,
            Comparison: self._comparison,
            IsNull: self._is_null,
            IsBool: self._is_bool,
            IsDistinct: self._is_distinct,
            InList: self._in_list,
            Between: self._between,
            Like: self._like,
            RegexMatch: self._regex,
            Member: self._member,
            Index: self._index,
            ListExpr: self._list,
            Call: self._call,
            Case: self._case,
            Cast: self._cast,
        }

    def compile(self, node: Node) -> RowFn:
        handler = self._dispatch.get(type(node))
        if handler is None:
            raise ExpressionError(f"cannot compile node of type {type(node).__name__}")
        return handler(node)

    def _guard(self, node: Node, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Wrap a runtime helper so its errors point at ``node``."""
        source = self.source
        pos, end = node.pos, node.end

        def guarded(*args: Any) -> Any:
            try:
                return fn(*args)
            except ExpressionError as exc:
                raise locate(exc, source, pos, end) from None

        return guarded

    # -- leaves -----------------------------------------------------------------------

    def _literal(self, node: Literal) -> RowFn:
        value = node.value
        # Containers are copied so callers cannot mutate the tree's constants.
        if isinstance(value, list):
            return lambda row: list(value)
        if isinstance(value, dict):
            return lambda row: dict(value)
        return lambda row: value

    def _column(self, node: Column) -> RowFn:
        name = node.name
        source, pos, end = self.source, node.pos, node.end

        def column(row: Row) -> Any:
            try:
                return row[name]
            except (KeyError, IndexError):
                raise locate(runtime.missing_column(name, row), source, pos, end) from None
            except TypeError:
                raise ExpressionError(f"rows must be mappings, not {type(row).__name__}") from None

        return column

    # -- operators ----------------------------------------------------------------------

    def _unary(self, node: Unary) -> RowFn:
        operand = self.compile(node.operand)
        op = self._guard(node, runtime.UNARY[node.op])
        return lambda row: op(operand(row))

    def _not(self, node: Not) -> RowFn:
        operand = self.compile(node.operand)
        logical_not = runtime.logical_not
        return lambda row: logical_not(operand(row))

    def _bool_op(self, node: BoolOp) -> RowFn:
        operands = tuple(self.compile(operand) for operand in node.operands)
        if node.op == "and":

            def conjunction(row: Row) -> Any:
                result: bool | None = True
                for operand in operands:
                    value = operand(row)
                    if value is True:
                        continue
                    if value is None:
                        result = None
                    elif not value:
                        return False
                return result

            return conjunction

        def disjunction(row: Row) -> Any:
            result: bool | None = False
            for operand in operands:
                value = operand(row)
                if value is True:
                    return True
                if value is None:
                    result = None
                elif value:
                    return True
            return result

        return disjunction
