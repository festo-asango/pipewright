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

    def _binary(self, node: BinaryOp) -> RowFn:
        left = self.compile(node.left)
        op = self._guard(node, runtime.ARITHMETIC[node.op])
        if isinstance(node.right, Literal) and not isinstance(node.right.value, (list, dict)):
            constant = node.right.value
            return lambda row: op(left(row), constant)
        right = self.compile(node.right)

        def binary(row: Row) -> Any:
            a = left(row)
            return op(a, right(row))

        return binary

    def _comparison(self, node: Comparison) -> RowFn:
        left = self.compile(node.left)
        op = self._guard(node, runtime.COMPARISON[node.op])
        if isinstance(node.right, Literal) and not isinstance(node.right.value, (list, dict)):
            constant = node.right.value
            return lambda row: op(left(row), constant)
        right = self.compile(node.right)

        def comparison(row: Row) -> Any:
            a = left(row)
            return op(a, right(row))

        return comparison

    def _is_null(self, node: IsNull) -> RowFn:
        operand = self.compile(node.operand)
        if node.negated:
            return lambda row: operand(row) is not None
        return lambda row: operand(row) is None

    def _is_bool(self, node: IsBool) -> RowFn:
        operand = self.compile(node.operand)
        expected, negated, is_bool = node.value, node.negated, runtime.is_bool
        return lambda row: is_bool(operand(row), expected, negated)

    def _is_distinct(self, node: IsDistinct) -> RowFn:
        left = self.compile(node.left)
        right = self.compile(node.right)
        op = self._guard(node, runtime.is_distinct)
        negated = node.negated

        def distinct(row: Row) -> Any:
            a = left(row)
            return op(a, right(row), negated)

        return distinct

    def _in_list(self, node: InList) -> RowFn:
        operand = self.compile(node.operand)
        negated = node.negated
        in_list = self._guard(node, runtime.in_list)
        if all(isinstance(item, Literal) for item in node.items):
            constants = tuple(item.value for item in node.items)  # type: ignore[attr-defined]
            if all(isinstance(c, _FAST_IN_TYPES) and not (isinstance(c, float) and math.isnan(c)) for c in constants):
                members = frozenset(constants)

                def fast_in(row: Row) -> Any:
                    value = operand(row)
                    if value is None:
                        return None
                    if type(value) in _FAST_IN_TYPES:
                        return (value in members) != negated
                    return in_list(value, constants, negated)

                return fast_in

            def constant_in(row: Row) -> Any:
                value = operand(row)
                if value is None:
                    return None
                return in_list(value, constants, negated)

            return constant_in
        items = tuple(self.compile(item) for item in node.items)

        def dynamic_in(row: Row) -> Any:
            value = operand(row)
            if value is None:
                return None
            return in_list(value, [item(row) for item in items], negated)

        return dynamic_in

    def _between(self, node: Between) -> RowFn:
        operand, low, high = (self.compile(child) for child in (node.operand, node.low, node.high))
        op = self._guard(node, runtime.between)
        negated = node.negated

        def between(row: Row) -> Any:
            value = operand(row)
            lower = low(row)
            return op(value, lower, high(row), negated)

        return between

    def _constant_pattern(self, pattern: Node, build: Callable[[str], re.Pattern[str]]) -> re.Pattern[str] | None:
        if isinstance(pattern, Literal) and isinstance(pattern.value, str):
            try:
                return build(pattern.value)
            except ExpressionError:
                return None
        return None

    def _matcher(self, node: Like | RegexMatch, regex: re.Pattern[str] | None, generic: Callable[..., Any]) -> RowFn:
        operand = self.compile(node.operand)
        negated, insensitive = node.negated, node.case_insensitive
        if regex is not None:
            test = regex.fullmatch if isinstance(node, Like) else regex.search
            to_text = runtime.to_text

            def constant_pattern(row: Row) -> Any:
                value = operand(row)
                if value is None:
                    return None
                return (test(to_text(value)) is not None) != negated

            return constant_pattern
        pattern = self.compile(node.pattern)
        op = self._guard(node, generic)

        def dynamic_pattern(row: Row) -> Any:
            value = operand(row)
            return op(value, pattern(row), negated, insensitive)

        return dynamic_pattern

    def _like(self, node: Like) -> RowFn:
        regex = self._constant_pattern(node.pattern, lambda text: runtime.like_pattern(text, node.case_insensitive))
        return self._matcher(node, regex, runtime.like)

    def _regex(self, node: RegexMatch) -> RowFn:
        regex = self._constant_pattern(node.pattern, lambda text: runtime.compile_regex(text, node.case_insensitive))
        return self._matcher(node, regex, runtime.regex_match)

    # -- structured access -----------------------------------------------------------

    def _member(self, node: Member) -> RowFn:
        operand = self.compile(node.operand)
        name = node.name
        op = self._guard(node, runtime.get_member)
        return lambda row: op(operand(row), name)

    def _index(self, node: Index) -> RowFn:
        operand = self.compile(node.operand)
        index = self.compile(node.index)
        op = self._guard(node, runtime.get_index)

        def subscript(row: Row) -> Any:
            container = operand(row)
            return op(container, index(row))

        return subscript

    def _list(self, node: ListExpr) -> RowFn:
        items = tuple(self.compile(item) for item in node.items)
        return lambda row: [item(row) for item in items]

    # -- calls, case, cast -----------------------------------------------------------------

    def _failing(self, node: Node, message: str) -> RowFn:
        source, pos = self.source, node.pos if node.pos >= 0 else None

        def fail(row: Row) -> Any:
            raise make_error(message, source, pos)

        return fail

    def _call(self, node: Call) -> RowFn:
        function = resolve(node.name)
        if function is None:
            return self._failing(node, f"unknown function {node.name!r}")
        problem = function.arity_error(len(node.args))
        if problem:
            return self._failing(node, problem)
        args = tuple(self.compile(arg) for arg in node.args)
        if function.lazy:
            call_lazy = self._guard(node, function.call_lazy)
            partial = functools.partial
            return lambda row: call_lazy([partial(arg, row) for arg in args])
        call = self._guard(node, function.call)
        if not args:
            return lambda row: call(())
        if len(args) == 1:
            (first,) = args
            return lambda row: call((first(row),))
        if len(args) == 2:
            first, second = args

            def call2(row: Row) -> Any:
                a = first(row)
                return call((a, second(row)))

            return call2
        return lambda row: call([arg(row) for arg in args])

    def _case(self, node: Case) -> RowFn:
        default = self.compile(node.default) if node.default is not None else None
        branches = tuple((self.compile(when.condition), self.compile(when.result)) for when in node.whens)
        if node.operand is None:
            truth = runtime.truth

            def searched(row: Row) -> Any:
                for condition, result in branches:
                    if truth(condition(row)) is True:
                        return result(row)
                return default(row) if default is not None else None

            return searched
        subject_fn = self.compile(node.operand)
        guards = tuple(self._guard(when, runtime.eq) for when in node.whens)

        def simple(row: Row) -> Any:
            subject = subject_fn(row)
            for (candidate, result), eq in zip(branches, guards):
                if eq(subject, candidate(row)) is True:
                    return result(row)
            return default(row) if default is not None else None

        return simple

    def _cast(self, node: Cast) -> RowFn:
        operand = self.compile(node.operand)
        target, safe = node.target, node.safe
        op = self._guard(node, runtime.cast_value)
        return lambda row: op(operand(row), target, safe)


def compile_tree(node: Node, *, source: str | None = None) -> RowFn:
    """Compile ``node`` into a ``row -> value`` callable."""
    return Compiler(source).compile(node)
