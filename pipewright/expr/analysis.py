"""Static analysis and rewriting helpers for expression trees.

These utilities let other subsystems reason about expressions without
evaluating them: which columns and functions an expression uses, whether it
is constant, splitting a filter into independent conjuncts (for predicate
push-down), renaming columns after a schema change and inlining derived
columns.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..core.errors import ExpressionError
from .diagnostics import did_you_mean, make_error
from .nodes import (
    BoolOp,
    Call,
    Column,
    Literal,
    Node,
    NodeTransformer,
    Parameter,
    conjunction,
    count_nodes,
    depth,
    walk,
)


def referenced_columns(node: Node) -> frozenset[str]:
    """Names of all columns read by ``node``."""
    return frozenset(current.name for current in walk(node) if isinstance(current, Column))


def column_order(node: Node) -> list[str]:
    """Referenced column names in order of first appearance in the source."""
    seen: dict[str, None] = {}
    for current in walk(node):
        if isinstance(current, Column):
            seen.setdefault(current.name, None)
    return list(seen)
