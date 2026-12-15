"""Parsing named aggregation specs into accumulator factories.

An aggregation is described per output column, e.g.::

    {
        "total": "sum(amount)",
        "n": "count(*)",
        "buyers": "count(distinct customer_id)",
        "p90": "percentile(latency, 0.9)",
        "revenue": "sum(price * quantity)",
        "paid": "sum(amount) filter (where status = 'paid')",
        "names": {"function": "string_agg", "column": "name", "options": {"separator": "; "}},
        "spread": ("max", "price"),
        "custom": lambda rows: ...,   # receives the group's rows
    }

Function names resolve through :data:`pipewright.core.registry.AGGREGATES`
(``avg``, ``median``, ``stddev``, ``mode``, ``list``...).  Extra positional
arguments map onto the accumulator's constructor parameters in order.
"""

from __future__ import annotations

import inspect
from typing import Any, Callable, Mapping, Sequence

from ..core.aggregates import Accumulator
from ..core.errors import NotFoundError, TransformError
from ..core.registry import AGGREGATES
from ..core.schema import Schema
from ..core.table import Row, hashable
from ..core.types import DataType
from .calls import parse_call
from .exprs import RowExpr, resolve


class _DistinctValues(Accumulator):
    """Feeds each distinct value once into an inner accumulator (mergeable)."""

    def __init__(self, factory: Callable[[], Accumulator]) -> None:
        self.factory = factory
        self.values: dict[Any, Any] = {}

    def _add(self, value: Any) -> None:
        self.values.setdefault(hashable(value), value)

    def result(self) -> Any:
        inner = self.factory()
        inner.add_many(self.values.values())
        return inner.result()

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, _DistinctValues)
        for key, value in other.values.items():
            self.values.setdefault(key, value)


class _RowsCallable(Accumulator):
    """Collects whole rows and hands them to a user callable at the end."""

    skips_nulls = False

    def __init__(self, fn: Callable[[list[Row]], Any]) -> None:
        self.fn = fn
        self.rows: list[Row] = []

    def _add(self, value: Any) -> None:
        self.rows.append(value)

    def result(self) -> Any:
        return self.fn(self.rows)

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, _RowsCallable)
        self.rows.extend(other.rows)
