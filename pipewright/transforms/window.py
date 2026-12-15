"""Window functions computed over ordered partitions.

A :class:`Window` evaluates named functions for every row, looking at the
other rows of its partition (rows sharing the ``partition_by`` values) in
``order_by`` order.  The output keeps the input row order and appends (or
replaces) one column per function.

Function syntax (string form)::

    row_number()  rank()  dense_rank()  percent_rank()  cume_dist()  ntile(4)
    lag(amount)  lag(amount, 2, 0)  lead(amount, 1)
    first_value(amount)  last_value(amount)  nth_value(amount, 3)
    diff(amount)  pct_change(amount, 1)
    cum_sum(amount)  cum_mean(amount)  cum_max(amount)  cum_count(*)   (also cumsum, cummax...)
    rolling_mean(amount, 7)  rolling_sum(amount, 3, 2)   (window size, min_periods)
    sum(amount)  avg(amount)  percentile(amount, 0.9)    (aggregate over the whole partition)

Rolling windows cover the current row and the ``size - 1`` preceding rows;
``min_periods`` (default 1) is the number of non-null values required for a
result.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any, Callable, Mapping, Sequence

from ..core.aggregates import Accumulator
from ..core.errors import NotFoundError, TransformError
from ..core.registry import AGGREGATES, TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, is_null
from .base import TableTransform, as_list, check_choice, check_int, infer_dtype
from .calls import CallSpec, parse_call
from .exprs import RowExpr, resolve
from .sort import SortSpec, parse_sort_keys, sort_key_function

_RANKING = ("row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile")
_OFFSET = ("lag", "lead", "diff", "pct_change")
_VALUE = ("first_value", "last_value", "nth_value")
_INT_RESULTS = ("row_number", "rank", "dense_rank", "ntile")


@dataclasses.dataclass
class WindowFunction:
    """A parsed window function definition."""

    output: str
    kind: str  # one of _RANKING, _OFFSET, _VALUE, "cumulative", "rolling", "aggregate"
    column: str | None = None
    expr: RowExpr | None = None
    aggregate: str | None = None
    agg_options: dict[str, Any] = dataclasses.field(default_factory=dict)
    offset: int = 1
    default: Any = None
    size: int = 0
    min_periods: int = 1
    source: str = ""

    def bind(self, schema: Schema) -> "WindowFunction":
        if self.column is not None:
            schema.field(self.column)
        if self.expr is not None:
            return dataclasses.replace(self, expr=self.expr.bind(schema))
        return self

    def input_type(self, schema: Schema) -> DataType:
        if self.column is not None:
            return schema.field(self.column).dtype
        if self.expr is not None:
            return self.expr.output_type
        return DataType.INT

    def output_type(self, schema: Schema) -> DataType:
        if self.kind in _INT_RESULTS:
            return DataType.INT
        if self.kind in ("percent_rank", "cume_dist", "pct_change"):
            return DataType.FLOAT
        input_type = self.input_type(schema)
        if self.kind == "diff":
            return DataType.DURATION if input_type in (DataType.DATE, DataType.DATETIME) else input_type
        if self.kind in ("cumulative", "rolling", "aggregate"):
            assert self.aggregate is not None
            return AGGREGATES.get(self.aggregate).output_type(input_type)
        return input_type

    def values(self, rows: Sequence[Row]) -> list[Any]:
        if self.column is not None:
            return [row[self.column] for row in rows]
        if self.expr is not None:
            return [self.expr.evaluate(row) for row in rows]
        return [1] * len(rows)

    def new_accumulator(self) -> Accumulator:
        assert self.aggregate is not None
        try:
            return AGGREGATES.get(self.aggregate)(**self.agg_options)
        except TypeError as exc:
            raise TransformError(f"window function {self.output!r}: invalid options: {exc}") from exc
