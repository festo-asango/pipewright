"""Rewrite expression trees into cheaper equivalent forms.

Rules applied bottom-up until a fixed point (or ``max_passes``) is reached:

* **constant folding** - any sub-tree whose children are literals is
  evaluated once, provided every function involved is deterministic.  If the
  evaluation fails, the sub-tree is left alone so the error still surfaces
  (only) when the expression is actually evaluated;
* **null propagation** - arithmetic, comparisons and pattern matches with a
  ``null`` literal operand become ``null``;
* **boolean simplification** - ``true and x`` -> ``x``, ``false and x`` ->
  ``false``, ``x or true`` -> ``true``, ``not not x`` -> ``x``, and ``not``
  pushed into comparisons and predicates (``not a < b`` -> ``a >= b``,
  ``not x in (...)`` -> ``x not in (...)``).  Removing an operand is only done
  when the remaining one is known to be boolean, because ``and``/``or``
  always produce booleans while ``x`` itself might be, say, a number;
* **dead branch elimination** - ``case`` arms whose condition is a constant
  false/null are dropped and a constant true arm becomes the ``else``;
  ``if``, ``coalesce`` and ``ifnull`` with constant arguments are reduced;
* ``x in (a)`` becomes ``x = a``.

Like SQL engines, the optimizer may skip evaluating sub-expressions that
cannot influence the result (``x and false`` is ``false`` without looking at
``x``), so an error that ``x`` would raise is not reported.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from ..core.errors import ExpressionError
from ..core.schema import Schema
from ..core.types import DataType
from . import runtime
from .evaluator import Evaluator
from .functions import resolve
from .nodes import (
    NEGATED_COMPARISON,
    Between,
    BinaryOp,
    BoolOp,
    Call,
    Case,
    Comparison,
    InList,
    IsBool,
    IsDistinct,
    IsNull,
    Like,
    Literal,
    Node,
    NodeTransformer,
    Not,
    RegexMatch,
    When,
    walk,
)
from .typecheck import TypeReport, check

_BOOLEAN_TYPES = frozenset({DataType.BOOL, DataType.NULL})
_NEGATABLE = (InList, Between, Like, RegexMatch, IsNull, IsBool, IsDistinct)


def is_deterministic(node: Node) -> bool:
    """True if evaluating ``node`` twice on the same row always gives the same result."""
    for current in walk(node):
        if isinstance(current, Call):
            try:
                function = resolve(current.name)
            except ExpressionError:
                return False
            if function is None or not function.deterministic:
                return False
    return True


class _Pass(NodeTransformer):
    """One bottom-up rewriting pass using type information from ``report``."""

    def __init__(self, report: TypeReport, optimizer: "Optimizer") -> None:
        self.report = report
        self.optimizer = optimizer
        self.evaluator = Evaluator()

    def note(self, rule: str) -> None:
        self.optimizer.applied.append(rule)

    def is_boolean(self, node: Node) -> bool:
        if isinstance(node, Literal):
            return node.value is None or isinstance(node.value, bool)
        return self.report.types.get(id(node)) in _BOOLEAN_TYPES

    def visit(self, node: Node, *args: Any, **kwargs: Any) -> Node:
        rewritten = super().visit(node)
        if self.optimizer.fold_constants:
            rewritten = self.fold(rewritten)
        return rewritten

    # -- constant folding -----------------------------------------------------------

    def fold(self, node: Node) -> Node:
        if isinstance(node, (Literal, When)):
            return node
        children = node.children()
        if not all(isinstance(child, Literal) for child in children):
            return node
        if isinstance(node, Call):
            function = resolve(node.name)
            if function is None or not function.deterministic or function.arity_error(len(node.args)):
                return node
        try:
            value = self.evaluator.evaluate(node)
        except ExpressionError:
            return node
        self.note(f"fold {type(node).__name__}")
        return Literal(value, pos=node.pos, end=node.end)

    # -- null propagation ------------------------------------------------------------

    def _null_operand(self, node: Node, *operands: Node) -> Node | None:
        if any(isinstance(operand, Literal) and operand.value is None for operand in operands):
            self.note("null propagation")
            return Literal(None, pos=node.pos, end=node.end)
        return None

    def visit_BinaryOp(self, node: BinaryOp) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        return self._null_operand(node, node.left, node.right) or node

    def visit_Comparison(self, node: Comparison) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        return self._null_operand(node, node.left, node.right) or node

    def visit_Like(self, node: Like) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        return self._null_operand(node, node.operand, node.pattern) or node

    def visit_RegexMatch(self, node: RegexMatch) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        return self._null_operand(node, node.operand, node.pattern) or node

    def visit_InList(self, node: InList) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        if isinstance(node.operand, Literal) and node.operand.value is None:
            self.note("null propagation")
            return Literal(None, pos=node.pos, end=node.end)
        if len(node.items) == 1:
            self.note("single-item in")
            op = "!=" if node.negated else "="
            return Comparison(op, node.operand, node.items[0], pos=node.pos, end=node.end)
        return node

    # -- boolean simplification ----------------------------------------------------------

    def visit_BoolOp(self, node: BoolOp) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        if not self.optimizer.simplify_booleans:
            return node
        absorbing = node.op == "or"  # true absorbs 'or', false absorbs 'and'
        kept: list[Node] = []
        changed = False
        for operand in node.operands:
            if isinstance(operand, Literal) and operand.value is not None:
                if runtime.truth(operand.value) is absorbing:
                    self.note(f"{node.op} absorbed by constant")
                    return Literal(absorbing, pos=node.pos, end=node.end)
                changed = True  # identity element: true in 'and', false in 'or'
            elif isinstance(operand, BoolOp) and operand.op == node.op:
                kept.extend(operand.operands)
                changed = True
            else:
                kept.append(operand)
        if not changed:
            return node
        if not kept:
            self.note(f"{node.op} of constants")
            return Literal(not absorbing, pos=node.pos, end=node.end)
        if len(kept) == 1:
            if self.is_boolean(kept[0]):
                self.note(f"{node.op} identity removed")
                return kept[0]
            return node
        self.note(f"{node.op} identity removed")
        return BoolOp(node.op, tuple(kept), pos=node.pos, end=node.end)

    def visit_Not(self, node: Not) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        if not self.optimizer.simplify_booleans:
            return node
        inner = node.operand
        if isinstance(inner, Not) and self.is_boolean(inner.operand):
            self.note("double negation")
            return inner.operand
        if isinstance(inner, Comparison):
            self.note("negated comparison")
            return Comparison(NEGATED_COMPARISON[inner.op], inner.left, inner.right, pos=node.pos, end=node.end)
        if isinstance(inner, _NEGATABLE):
            self.note("negated predicate")
            return _flip(inner).at(node.pos, node.end)
        return node

    # -- dead branches -------------------------------------------------------------------

    def visit_Case(self, node: Case) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        if not self.optimizer.prune_branches:
            return node
        kept: list[When] = []
        default = node.default
        for when in node.whens:
            outcome = self._branch_outcome(node.operand, when.condition)
            if outcome is False:
                continue
            if outcome is True:
                default = when.result
                break
            kept.append(when)
        if len(kept) == len(node.whens) and default is node.default:
            return node
        self.note("dead case branch")
        if not kept:
            return default if default is not None else Literal(None, pos=node.pos, end=node.end)
        return Case(node.operand, tuple(kept), default, pos=node.pos, end=node.end)

    def _branch_outcome(self, operand: Node | None, condition: Node) -> bool | None:
        """True/False when a branch is certainly taken/skipped, ``None`` if unknown."""
        if operand is None:
            if isinstance(condition, Literal):
                return runtime.truth(condition.value) is True
            return None
        if isinstance(operand, Literal) and isinstance(condition, Literal):
            try:
                return runtime.eq(operand.value, condition.value) is True
            except ExpressionError:
                return None
        if isinstance(condition, Literal) and condition.value is None:
            return False
        return None

    def visit_Call(self, node: Call) -> Node:
        node = self.generic_visit(node)  # type: ignore[assignment]
        if not self.optimizer.prune_branches:
            return node
        args = node.args
        if node.name in ("if", "iif") and len(args) in (2, 3) and isinstance(args[0], Literal):
            self.note("constant if")
            if runtime.truth(args[0].value):
                return args[1]
            return args[2] if len(args) == 3 else Literal(None, pos=node.pos, end=node.end)
        if node.name == "coalesce" and args:
            kept: list[Node] = []
            for arg in args:
                if isinstance(arg, Literal) and arg.value is None:
                    continue
                kept.append(arg)
                if isinstance(arg, Literal):
                    break
            if len(kept) == len(args):
                return node
            self.note("coalesce pruned")
            if not kept:
                return Literal(None, pos=node.pos, end=node.end)
            if len(kept) == 1:
                return kept[0]
            return Call(node.name, tuple(kept), pos=node.pos, end=node.end)
        if node.name in ("ifnull", "nvl") and len(args) == 2 and isinstance(args[0], Literal):
            self.note("constant ifnull")
            return args[1] if args[0].value is None else args[0]
        return node


def _flip(node: Node) -> Node:
    """Logical complement of a negatable predicate."""
    return dataclasses.replace(node, negated=not node.negated)  # type: ignore[call-arg, attr-defined]


class Optimizer:
    """Configurable optimizer; :attr:`applied` lists the rules that fired."""

    def __init__(
        self,
        schema: Schema | None = None,
        *,
        fold_constants: bool = True,
        simplify_booleans: bool = True,
        prune_branches: bool = True,
        max_passes: int = 8,
    ) -> None:
        self.schema = schema
        self.fold_constants = fold_constants
        self.simplify_booleans = simplify_booleans
        self.prune_branches = prune_branches
        self.max_passes = max_passes
        self.applied: list[str] = []

    def optimize(self, node: Node) -> Node:
        """Return an equivalent, usually smaller, tree."""
        for _ in range(self.max_passes):
            report = check(node, self.schema, require_columns=False)
            rewritten = _Pass(report, self).visit(node)
            if rewritten is node:
                break
            node = rewritten
        return node


def optimize(node: Node, schema: Schema | None = None) -> Node:
    """Optimize ``node`` with every rule enabled."""
    return Optimizer(schema).optimize(node)
