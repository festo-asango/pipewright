"""Rule-based rewriting of logical plans.

:func:`optimize` applies three passes that preserve the plan's output:

1. **Constant folding** evaluates deterministic constant sub-expressions,
   simplifies ``AND``/``OR`` with constant sides and drops filters that
   are always TRUE (always-FALSE ones become an empty ``Values`` node).
2. **Predicate pushdown** moves filter conjuncts through projections,
   sorts, ``DISTINCT`` and group keys, and into join inputs or conditions;
   outer joins only accept predicates on their preserved side.
3. **Projection pruning** narrows scans and drops unused columns,
   aggregates and window functions.

Expressions with subqueries or non-deterministic functions are never folded
or moved, and operators evaluating correlated subqueries keep their input
layout because the subquery plans address it by position.
"""

from __future__ import annotations

import dataclasses
from typing import Callable, Iterable

from ..core.errors import QueryError
from ..core.types import DataType, type_of
from .ast import (
    Between,
    BinaryOp,
    Case,
    Cast,
    Expr,
    FunctionCall,
    InList,
    InputRef,
    IsNull,
    Like,
    Literal,
    Node,
    SubqueryExpr,
    UnaryOp,
    WhenClause,
    conjunction,
    conjuncts,
    input_indices,
    remap_inputs,
    shift_inputs,
    transform,
)
from .compiler import evaluate_constant
from .executor import ExecutionContext
from .functions import is_volatile
from .plan import (
    Aggregate,
    Distinct,
    Filter,
    Join,
    Limit,
    PlanNode,
    Project,
    Scan,
    SetOperation,
    Sort,
    Values,
    Window,
    map_expressions,
)
from .sqltypes import infer_type

__all__ = ["fold_constants", "optimize", "prune_columns", "push_down_predicates"]

_FOLDABLE = (UnaryOp, BinaryOp, FunctionCall, Case, Cast, InList, Between, Like, IsNull)
