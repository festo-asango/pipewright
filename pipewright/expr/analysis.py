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


def referenced_functions(node: Node) -> frozenset[str]:
    """Names (as written, lower-cased) of all functions called by ``node``."""
    return frozenset(current.name for current in walk(node) if isinstance(current, Call))


def parameters(node: Node) -> frozenset[str]:
    """Names of the ``$name`` parameters used by ``node``."""
    return frozenset(current.name for current in walk(node) if isinstance(current, Parameter))


class _Binder(NodeTransformer):
    def __init__(self, values: Mapping[str, Any], source: str | None, partial: bool) -> None:
        self.values = values
        self.source = source
        self.partial = partial

    def visit_Parameter(self, node: Parameter) -> Node:
        if node.name in self.values:
            return Literal(self.values[node.name], pos=node.pos, end=node.end)
        if self.partial:
            return node
        raise make_error(
            f"parameter ${node.name} has no value",
            self.source,
            node.pos if node.pos >= 0 else None,
            end=node.end if node.end >= 0 else None,
            hint=did_you_mean(node.name, list(self.values)) or "pass params={...} when compiling",
        )


def bind_parameters(node: Node, values: Mapping[str, Any], *, source: str | None = None, partial: bool = False) -> Node:
    """Replace ``$name`` parameters by literal values.

    Unknown parameters raise :class:`ExpressionError` unless ``partial`` is
    true, in which case they are left in place for a later binding.
    """
    return _Binder(values, source, partial).visit(node)


def is_constant(node: Node) -> bool:
    """True if ``node`` reads no columns (it may still call non-deterministic functions)."""
    return not any(isinstance(current, Column) for current in walk(node))


def split_conjuncts(node: Node) -> list[Node]:
    """Split ``a and b and c`` into ``[a, b, c]``; other nodes give ``[node]``.

    A ``true`` literal yields an empty list, so ``conjunction(split_conjuncts(x))``
    round-trips.
    """
    if isinstance(node, BoolOp) and node.op == "and":
        parts: list[Node] = []
        for operand in node.operands:
            parts.extend(split_conjuncts(operand))
        return parts
    if isinstance(node, Literal) and node.value is True:
        return []
    return [node]


def partition_conjuncts(node: Node, available: set[str] | frozenset[str]) -> tuple[Node, Node]:
    """Split a predicate into the part using only ``available`` columns and the rest.

    Returns ``(pushable, remaining)``; either may be the literal ``true``.
    Useful for pushing filters below joins or projections.
    """
    pushable: list[Node] = []
    remaining: list[Node] = []
    for part in split_conjuncts(node):
        (pushable if referenced_columns(part) <= set(available) else remaining).append(part)
    return conjunction(pushable), conjunction(remaining)


class _Renamer(NodeTransformer):
    def __init__(self, mapping: Mapping[str, str]) -> None:
        self.mapping = mapping

    def visit_Column(self, node: Column) -> Node:
        new_name = self.mapping.get(node.name)
        if new_name is None or new_name == node.name:
            return node
        return Column(new_name, pos=node.pos, end=node.end)


def rename_columns(node: Node, mapping: Mapping[str, str]) -> Node:
    """Return ``node`` with column references renamed according to ``mapping``."""
    return _Renamer(mapping).visit(node)


class _Substituter(NodeTransformer):
    def __init__(self, replacements: Mapping[str, Node]) -> None:
        self.replacements = replacements

    def visit_Column(self, node: Column) -> Node:
        return self.replacements.get(node.name, node)


def substitute(node: Node, replacements: Mapping[str, Node], *, max_rounds: int = 32) -> Node:
    """Replace column references by expressions, e.g. to inline derived columns.

    Replacements may themselves refer to other replaced columns; substitution
    repeats until no replaced column remains.  Cyclic definitions raise
    :class:`ExpressionError`.
    """
    current = node
    for _ in range(max_rounds):
        if not referenced_columns(current) & set(replacements):
            return current
        current = _Substituter(replacements).visit(current)
    cycle = sorted(referenced_columns(current) & set(replacements))
    raise ExpressionError(f"cyclic column definitions involving {', '.join(map(repr, cycle))}")


def complexity(node: Node) -> dict[str, int]:
    """Size metrics: node count, tree depth, column references and function calls."""
    nodes = list(walk(node))
    return {
        "nodes": count_nodes(node),
        "depth": depth(node),
        "columns": sum(1 for n in nodes if isinstance(n, Column)),
        "calls": sum(1 for n in nodes if isinstance(n, Call)),
    }
