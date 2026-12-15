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
