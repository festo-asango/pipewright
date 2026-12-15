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
