"""Text rendering of logical plans for ``EXPLAIN``.

Each operator is printed on its own line with its inputs indented below;
subqueries are printed beneath the operator that evaluates them.
"""

from __future__ import annotations

from .ast import SubqueryExpr
from .plan import PlanNode

__all__ = ["render_plan"]


def _subqueries(node: PlanNode) -> list[SubqueryExpr]:
    found: list[SubqueryExpr] = []
    for expr in node.expressions():
        for sub in expr.walk():
            if isinstance(sub, SubqueryExpr) and sub not in found:
                found.append(sub)
    return found


def render_plan(plan: PlanNode, *, indent: str = "  ") -> str:
    """Render ``plan`` as an indented operator tree."""
    lines: list[str] = []

    def visit(node: PlanNode, depth: int) -> None:
        lines.append(indent * depth + node.describe())
        for sub in _subqueries(node):
            label = f"{sub.kind} subquery" + (" (correlated)" if sub.correlated else "")
            lines.append(indent * (depth + 1) + f"SubPlan {label}")
            visit(sub.plan, depth + 2)
        for child in node.inputs():
            visit(child, depth + 1)

    visit(plan, 0)
    return "\n".join(lines)
