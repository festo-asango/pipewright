"""Pivoting between long and wide layouts."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.aggregates import make_accumulator
from ..core.errors import NotFoundError, TransformError
from ..core.registry import AGGREGATES, TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, SortKey, is_null
from .base import TableTransform, as_list, infer_dtype
from .columns import SelectorSpec, select_columns
from .naming import check_unique, dedupe_names, sanitize


@TRANSFORMS.register("pivot", aliases=("pivot_wider",))
class Pivot(TableTransform):
    """Spread the distinct values of ``columns`` into new columns.

    Rows are grouped by ``index``; each distinct value of the ``columns``
    column becomes an output column holding the aggregate of ``values``.
    With several value columns, outputs are named
    ``<value column><separator><pivot value>``.

    Options:
        index: column(s) identifying output rows.
        columns: the column whose values become column names.
        values: value column(s) to aggregate.
        aggregate: registered aggregate name (default ``first``); a
            mapping gives one aggregate per value column.
        fill_value: written where a combination has no rows.
        separator: joins value column and pivot value in output names.
        column_values: explicit list (and order) of pivot values; others are
            ignored.  Without it, values appear sorted.
        sanitize_names: turn pivot values into identifier-safe names.
    """

    name = "pivot"

    def __init__(
        self,
        index: str | Sequence[str],
        columns: str,
        values: str | Sequence[str],
        aggregate: str | Mapping[str, str] = "first",
        fill_value: Any = None,
        separator: str = "_",
        column_values: Sequence[Any] | None = None,
        sanitize_names: bool = False,
    ) -> None:
        self.index = as_list(index, "index", allow_empty=False)
        if not isinstance(columns, str):
            raise TransformError("pivot 'columns' must be a single column name")
        self.columns = columns
        self.values = as_list(values, "values", allow_empty=False)
        self.aggregate = aggregate
        if isinstance(aggregate, Mapping):
            missing = [v for v in self.values if v not in aggregate]
            if missing:
                raise TransformError(f"pivot 'aggregate' has no entry for value column(s) {missing}")
            self._aggregates = {v: _aggregate_name(aggregate[v]) for v in self.values}
        else:
            name = _aggregate_name(aggregate)
            self._aggregates = {v: name for v in self.values}
        self.fill_value = fill_value
        self.separator = separator
        self.column_values = list(column_values) if column_values is not None else None
        self.sanitize_names = bool(sanitize_names)
        overlap = set(self.index) & ({columns} | set(self.values))
        if overlap:
            raise TransformError(f"pivot index overlaps pivot/value columns: {sorted(overlap)}")
