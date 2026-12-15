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

    def visit_Comparison(self, node: Comparison, row: Row) -> Any:
        left = self.visit(node.left, row)
        right = self.visit(node.right, row)
        try:
            return runtime.COMPARISON[node.op](left, right)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_IsNull(self, node: IsNull, row: Row) -> bool:
        is_null = self.visit(node.operand, row) is None
        return not is_null if node.negated else is_null

    def visit_IsBool(self, node: IsBool, row: Row) -> bool:
        return runtime.is_bool(self.visit(node.operand, row), node.value, node.negated)

    def visit_IsDistinct(self, node: IsDistinct, row: Row) -> bool:
        left = self.visit(node.left, row)
        right = self.visit(node.right, row)
        try:
            return runtime.is_distinct(left, right, node.negated)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_InList(self, node: InList, row: Row) -> Any:
        value = self.visit(node.operand, row)
        if value is None:
            return None
        items = [self.visit(item, row) for item in node.items]
        try:
            return runtime.in_list(value, items, node.negated)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_Between(self, node: Between, row: Row) -> Any:
        value = self.visit(node.operand, row)
        low = self.visit(node.low, row)
        high = self.visit(node.high, row)
        try:
            return runtime.between(value, low, high, node.negated)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_Like(self, node: Like, row: Row) -> Any:
        value = self.visit(node.operand, row)
        pattern = self.visit(node.pattern, row)
        try:
            return runtime.like(value, pattern, node.negated, node.case_insensitive)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_RegexMatch(self, node: RegexMatch, row: Row) -> Any:
        value = self.visit(node.operand, row)
        pattern = self.visit(node.pattern, row)
        try:
            return runtime.regex_match(value, pattern, node.negated, node.case_insensitive)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    # -- structured access ------------------------------------------------------------

    def visit_Member(self, node: Member, row: Row) -> Any:
        try:
            return runtime.get_member(self.visit(node.operand, row), node.name)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_Index(self, node: Index, row: Row) -> Any:
        container = self.visit(node.operand, row)
        key = self.visit(node.index, row)
        try:
            return runtime.get_index(container, key)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_ListExpr(self, node: ListExpr, row: Row) -> list[Any]:
        return [self.visit(item, row) for item in node.items]

    # -- calls, case, cast --------------------------------------------------------------

    def visit_Call(self, node: Call, row: Row) -> Any:
        function = self.function(node)
        problem = function.arity_error(len(node.args))
        if problem:
            raise make_error(problem, self.source, node.pos if node.pos >= 0 else None)
        try:
            if function.lazy:
                return function.call_lazy([_Thunk(self, arg, row) for arg in node.args])
            return function.call([self.visit(arg, row) for arg in node.args])
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def visit_Case(self, node: Case, row: Row) -> Any:
        if node.operand is None:
            for when in node.whens:
                if runtime.truth(self.visit(when.condition, row)) is True:
                    return self.visit(when.result, row)
        else:
            subject = self.visit(node.operand, row)
            for when in node.whens:
                candidate = self.visit(when.condition, row)
                try:
                    matched = runtime.eq(subject, candidate)
                except ExpressionError as exc:
                    raise self._locate(exc, when) from None
                if matched is True:
                    return self.visit(when.result, row)
        if node.default is not None:
            return self.visit(node.default, row)
        return None

    def visit_When(self, node: When, row: Row) -> Any:
        raise ExpressionError("'when' clauses can only be evaluated as part of a case expression")

    def visit_Cast(self, node: Cast, row: Row) -> Any:
        value = self.visit(node.operand, row)
        try:
            return runtime.cast_value(value, node.target, node.safe)
        except ExpressionError as exc:
            raise self._locate(exc, node) from None

    def generic_visit(self, node: Node, *args: Any, **kwargs: Any) -> Any:
        raise ExpressionError(f"cannot evaluate node of type {type(node).__name__}")


class _Thunk:
    """Deferred evaluation of one argument of a lazy function."""

    __slots__ = ("evaluator", "node", "row")

    def __init__(self, evaluator: Evaluator, node: Node, row: Row) -> None:
        self.evaluator = evaluator
        self.node = node
        self.row = row

    def __call__(self) -> Any:
        return self.evaluator.visit(self.node, self.row)


def evaluate_tree(node: Node, row: Row | None = None, *, source: str | None = None) -> Any:
    """Evaluate ``node`` once with a fresh :class:`Evaluator`."""
    return Evaluator(source).evaluate(node, row)
