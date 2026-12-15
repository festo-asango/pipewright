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
