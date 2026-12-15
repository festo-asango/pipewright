"""Reference tree-walking interpreter.

:class:`Evaluator` executes an expression tree directly against a row.  It is
the readable specification of the language semantics: the closure compiler
(:mod:`pipewright.expr.compiler`) must produce exactly the same results and
errors, which the test-suite verifies by running both on the same inputs.

All value-level rules (null propagation, three-valued logic, comparisons,
pattern matching ...) live in :mod:`pipewright.expr.runtime`; this module
only decides *what* to evaluate and in which order, including the
short-circuiting of ``and``, ``or``, ``case`` and lazy functions.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..core.errors import ExpressionError
from . import runtime
from .diagnostics import locate, make_error
from .functions import ScalarFunction, resolve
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
    NodeVisitor,
    Not,
    Parameter,
    RegexMatch,
    Unary,
    When,
)

Row = Mapping[str, Any]


class Evaluator(NodeVisitor[Any]):
    """Evaluates expression trees against rows.

    ``source`` (optional) is attached to runtime errors so they can point at
    the offending sub-expression.  Function lookups are cached per instance.
    """

    def __init__(self, source: str | None = None) -> None:
        self.source = source
        self._functions: dict[str, ScalarFunction] = {}

    def evaluate(self, node: Node, row: Row | None = None) -> Any:
        """Evaluate ``node`` against ``row`` (an empty row by default)."""
        return self.visit(node, row if row is not None else {})

    def _locate(self, error: ExpressionError, node: Node) -> ExpressionError:
        return locate(error, self.source, node.pos, node.end)

    def function(self, node: Call) -> ScalarFunction:
        cached = self._functions.get(node.name)
        if cached is not None:
            return cached
        function = resolve(node.name)
        if function is None:
            raise make_error(f"unknown function {node.name!r}", self.source, node.pos if node.pos >= 0 else None)
        self._functions[node.name] = function
        return function

    # -- leaves ----------------------------------------------------------------------

    def visit_Literal(self, node: Literal, row: Row) -> Any:
        value = node.value
        # Containers are copied so callers cannot mutate the tree's constants.
        if isinstance(value, list):
            return list(value)
        if isinstance(value, dict):
            return dict(value)
        return value

    def visit_Column(self, node: Column, row: Row) -> Any:
        try:
            return row[node.name]
        except (KeyError, IndexError):
            raise self._locate(runtime.missing_column(node.name, row), node) from None
        except TypeError:
            raise ExpressionError(f"rows must be mappings, not {type(row).__name__}") from None

    def visit_Parameter(self, node: Parameter, row: Row) -> Any:
        raise make_error(f"parameter ${node.name} has no value", self.source, node.pos if node.pos >= 0 else None)

    # -- operators -------------------------------------------------------------------

    def visit_Unary(self, node: Unary, row: Row) -> Any:
        value = self.visit(node.operand, row)
        try:
            return runtime.UNARY[node.op](value)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_Not(self, node: Not, row: Row) -> Any:
        return runtime.logical_not(self.visit(node.operand, row))

    def visit_BoolOp(self, node: BoolOp, row: Row) -> Any:
        if node.op == "and":
            result: bool | None = True
            for operand in node.operands:
                value = runtime.truth(self.visit(operand, row))
                if value is False:
                    return False
                if value is None:
                    result = None
            return result
        result = False
        for operand in node.operands:
            value = runtime.truth(self.visit(operand, row))
            if value is True:
                return True
            if value is None:
                result = None
        return result

    def visit_BinaryOp(self, node: BinaryOp, row: Row) -> Any:
        left = self.visit(node.left, row)
        right = self.visit(node.right, row)
        try:
            return runtime.ARITHMETIC[node.op](left, right)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None
