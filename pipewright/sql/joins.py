"""Join algorithms.

:func:`split_join_condition` separates the equality conjuncts that compare
a left-side expression with a right-side expression (the *equi keys*) from
the rest of an ``ON`` condition (the *residual*).  When equi keys exist the
executor uses :func:`hash_join`, which builds a hash table on the right input
and probes it with the left rows; otherwise it falls back to
:func:`nested_loop_join`.  Both support inner, left, right and full outer
joins with SQL semantics: NULL keys never match and outer joins pad the
missing side with NULLs.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from ..core.table import hashable
from ..core.types import is_null
from .ast import BinaryOp, Expr, conjuncts, input_indices, shift_inputs
from .functions import is_volatile

__all__ = ["hash_join", "nested_loop_join", "split_join_condition"]

Row = tuple[Any, ...]
RowFn = Callable[[Row], Any]
KeyFn = Callable[[Row], tuple[Any, ...]]


def _side(expr: Expr, left_width: int) -> str:
    """Classify which join input ``expr`` reads: left, right, both or none."""
    if is_volatile(expr):
        return "both"
    indices = input_indices(expr)
    if not indices:
        return "none"
    if all(i < left_width for i in indices):
        return "left"
    if all(i >= left_width for i in indices):
        return "right"
    return "both"


def split_join_condition(condition: Expr | None, left_width: int) -> tuple[list[tuple[Expr, Expr]], list[Expr]]:
    """Split ``condition`` into equi-join key pairs and residual conjuncts.

    Key expressions are returned relative to their own input: the right key
    is shifted so that position 0 is the first right-side column.
    """
    keys: list[tuple[Expr, Expr]] = []
    residual: list[Expr] = []
    for part in conjuncts(condition):
        if isinstance(part, BinaryOp) and part.op == "=":
            left_side = _side(part.left, left_width)
            right_side = _side(part.right, left_width)
            if left_side == "left" and right_side == "right":
                keys.append((part.left, shift_inputs(part.right, -left_width)))
                continue
            if left_side == "right" and right_side == "left":
                keys.append((part.right, shift_inputs(part.left, -left_width)))
                continue
        residual.append(part)
    return keys, residual


def _has_null(key: tuple[Any, ...]) -> bool:
    return any(is_null(v) for v in key)


def _normalise(key: tuple[Any, ...]) -> tuple[Any, ...]:
    return tuple(hashable(v) for v in key)


def hash_join(
    left_rows: Sequence[Row],
    right_rows: Sequence[Row],
    left_key: KeyFn,
    right_key: KeyFn,
    residual: RowFn | None,
    kind: str,
    left_width: int,
    right_width: int,
) -> list[Row]:
    """Equi-join using a hash table built on the right input.

    ``residual`` (if any) is evaluated on the concatenated row and must
    return TRUE for a pair to match.  Output order follows the left input;
    unmatched right rows of right/full joins come last.
    """
    buckets: dict[tuple[Any, ...], list[int]] = {}
    for index, row in enumerate(right_rows):
        key = right_key(row)
        if not _has_null(key):
            buckets.setdefault(_normalise(key), []).append(index)
    keep_left = kind in ("left", "full")
    keep_right = kind in ("right", "full")
    right_matched = [False] * len(right_rows) if keep_right else []
    null_right = (None,) * right_width
    out: list[Row] = []
    for row in left_rows:
        key = left_key(row)
        matched = False
        if not _has_null(key):
            for index in buckets.get(_normalise(key), ()):
                combined = row + right_rows[index]
                if residual is None or residual(combined) is True:
                    out.append(combined)
                    matched = True
                    if keep_right:
                        right_matched[index] = True
        if not matched and keep_left:
            out.append(row + null_right)
    if keep_right:
        null_left = (None,) * left_width
        out.extend(null_left + row for row, seen in zip(right_rows, right_matched) if not seen)
    return out


def nested_loop_join(
    left_rows: Sequence[Row],
    right_rows: Sequence[Row],
    predicate: RowFn | None,
    kind: str,
    left_width: int,
    right_width: int,
) -> list[Row]:
    """Compare every pair of rows; ``predicate=None`` produces a cross product."""
    if predicate is None and kind in ("inner", "cross"):
        return [left + right for left in left_rows for right in right_rows]
    keep_left = kind in ("left", "full")
    keep_right = kind in ("right", "full")
    right_matched = [False] * len(right_rows)
    null_right = (None,) * right_width
    out: list[Row] = []
    for left in left_rows:
        matched = False
        for index, right in enumerate(right_rows):
            combined = left + right
            if predicate is None or predicate(combined) is True:
                out.append(combined)
                matched = True
                right_matched[index] = True
        if not matched and keep_left:
            out.append(left + null_right)
    if keep_right:
        null_left = (None,) * left_width
        out.extend(null_left + row for row, seen in zip(right_rows, right_matched) if not seen)
    return out
