"""Evaluation of window functions.

A :class:`WindowEvaluator` partitions the input rows by ``PARTITION BY``,
orders each partition by ``ORDER BY`` and computes ``row_number``,
``rank``, ``dense_rank``, ``lag``, ``lead``, ``first_value``,
``last_value`` or any registered aggregate for every row.  The frame runs
from the start of the partition to the last peer of the current row when
the window is ordered (giving running totals) and covers the whole
partition otherwise.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Sequence

from ..core.aggregates import make_accumulator
from ..core.errors import QueryError
from ..core.table import hashable
from .ast import WindowCall
from .compiler import compile_expr
from .values import compare_for_sort, sort_rows

if TYPE_CHECKING:
    from .executor import ExecutionContext

__all__ = ["WindowEvaluator"]

Row = tuple[Any, ...]


class WindowEvaluator:
    """Compiled form of one window function call."""

    def __init__(self, call: WindowCall, ctx: "ExecutionContext") -> None:
        self.call = call
        self.partition = [compile_expr(e, ctx) for e in call.partition_by]
        self.order = [compile_expr(item.expr, ctx) for item in call.order_by]
        self.directions = [(item.descending, item.effective_nulls_first) for item in call.order_by]
        self.args = [compile_expr(a, ctx) for a in call.args]
        self.offset = 1
        if call.name in ("lag", "lead") and len(call.args) > 1:
            offset = call.args[1].value  # type: ignore[attr-defined]
            if not isinstance(offset, int) or isinstance(offset, bool):
                raise QueryError(f"{call.name}() offset must be an integer, got {offset!r}")
            self.offset = offset

    def evaluate(self, rows: Sequence[Row]) -> list[Any]:
        """Return the function value for each row, in input order."""
        results: list[Any] = [None] * len(rows)
        for indices in self._partitions(rows):
            if self.order:
                keys = [lambda i, fn=fn: fn(rows[i]) for fn in self.order]
                indices = sort_rows(indices, keys, self.directions)
            order_values = [tuple(fn(rows[i]) for fn in self.order) for i in indices]
            values = self._evaluate_partition(rows, indices, order_values)
            for position, value in zip(indices, values):
                results[position] = value
        return results

    def _partitions(self, rows: Sequence[Row]) -> list[list[int]]:
        if not self.partition:
            return [list(range(len(rows)))]
        groups: dict[tuple[Any, ...], list[int]] = {}
        for index, row in enumerate(rows):
            key = tuple(hashable(fn(row)) for fn in self.partition)
            groups.setdefault(key, []).append(index)
        return list(groups.values())

    def _peer_bounds(self, order_values: list[tuple[Any, ...]]) -> tuple[list[int], list[int]]:
        """First and last position of each row's peer group (equal sort keys)."""
        size = len(order_values)
        starts = [0] * size
        ends = [0] * size
        start = 0
        for position in range(1, size + 1):
            if position == size or not self._peers(order_values[position - 1], order_values[position]):
                for member in range(start, position):
                    starts[member] = start
                    ends[member] = position - 1
                start = position
        return starts, ends

    @staticmethod
    def _peers(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
        return all(compare_for_sort(x, y, False, False) == 0 for x, y in zip(a, b))

    def _evaluate_partition(self, rows: Sequence[Row], indices: list[int], order_values: list[tuple[Any, ...]]) -> list[Any]:
        name = self.call.name
        size = len(indices)
        starts, ends = self._peer_bounds(order_values)
        if name == "row_number":
            return list(range(1, size + 1))
        if name == "rank":
            return [starts[j] + 1 for j in range(size)]
        if name == "dense_rank":
            out, rank = [], 0
            for j in range(size):
                if starts[j] == j:
                    rank += 1
                out.append(rank)
            return out
        if name in ("lag", "lead"):
            return self._shift(rows, indices, name)
        # The frame of row j ends at frame_end[j]; it always starts at the partition start.
        frame_end = ends if self.order else [size - 1] * size
        if name == "first_value":
            first = self.args[0](rows[indices[0]]) if indices else None
            return [first] * size
        if name == "last_value":
            value = self.args[0]
            return [value(rows[indices[end]]) for end in frame_end]
        return self._aggregate(rows, indices, frame_end)

    def _shift(self, rows: Sequence[Row], indices: list[int], name: str) -> list[Any]:
        value = self.args[0]
        default: Callable[[Row], Any] = self.args[2] if len(self.args) > 2 else (lambda row: None)
        step = -self.offset if name == "lag" else self.offset
        out = []
        for j, index in enumerate(indices):
            target = j + step
            if 0 <= target < len(indices):
                out.append(value(rows[indices[target]]))
            else:
                out.append(default(rows[index]))
        return out

    def _aggregate(self, rows: Sequence[Row], indices: list[int], frame_end: list[int]) -> list[Any]:
        aggregate = self.call.aggregate
        if aggregate is None:
            raise QueryError(f"{self.call.name}() is not a window function")
        value = self.args[0] if self.args else (lambda row: True)
        accumulator = make_accumulator(aggregate)
        added = 0
        out: list[Any] = []
        # Frames only grow from row to row, so one accumulator serves the partition.
        for end in frame_end:
            while added <= end:
                try:
                    accumulator.add(value(rows[indices[added]]))
                except (TypeError, ValueError, ArithmeticError) as exc:
                    raise QueryError(f"cannot compute {self.call.to_sql()}: {exc}") from None
                added += 1
            out.append(accumulator.result())
        return out
