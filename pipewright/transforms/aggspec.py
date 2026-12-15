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


class AggregateSpec:
    """One named output of an aggregation."""

    def __init__(
        self,
        output: str,
        function: str,
        *,
        column: str | None = None,
        expr: RowExpr | None = None,
        options: Mapping[str, Any] | None = None,
        where: RowExpr | None = None,
        distinct: bool = False,
        row_fn: Callable[[list[Row]], Any] | None = None,
        source: str = "",
    ) -> None:
        self.output = output
        self.function = function
        self.column = column
        self.expr = expr
        self.options = dict(options or {})
        self.where = where
        self.distinct = distinct
        self.row_fn = row_fn
        self.source = source or function
        if row_fn is None:
            try:
                self.cls = AGGREGATES.get(function)
            except NotFoundError as exc:
                raise TransformError(f"aggregation {output!r}: {exc.message}", details={"output": output}) from exc
            self.new_accumulator()  # validate options early

    @property
    def counts_rows(self) -> bool:
        """True for ``count(*)``: every row counts, no value is read."""
        return self.column is None and self.expr is None and self.row_fn is None

    def new_accumulator(self) -> Accumulator:
        if self.row_fn is not None:
            return _RowsCallable(self.row_fn)

        def build() -> Accumulator:
            try:
                return self.cls(**self.options)
            except TypeError as exc:
                raise TransformError(
                    f"aggregation {self.output!r}: invalid options for {self.function}: {exc}",
                    details={"output": self.output, "options": self.options},
                ) from exc

        return _DistinctValues(build) if self.distinct else build()

    def bind(self, schema: Schema) -> "AggregateSpec":
        """Validate column references against ``schema``; returns a bound copy."""
        bound = AggregateSpec.__new__(AggregateSpec)
        bound.__dict__.update(self.__dict__)
        if self.column is not None:
            schema.field(self.column)
        if self.expr is not None:
            bound.expr = self.expr.bind(schema)
        if self.where is not None:
            bound.where = self.where.bind(schema)
        return bound

    def value(self, row: Row, index: int | None = None) -> Any:
        if self.row_fn is not None:
            return row
        if self.column is not None:
            return row[self.column]
        if self.expr is not None:
            return self.expr.evaluate(row, index)
        return 1

    def accepts(self, row: Row, index: int | None = None) -> bool:
        return self.where is None or self.where.test(row, index)

    def output_type(self, schema: Schema) -> DataType:
        if self.row_fn is not None:
            return DataType.ANY
        if self.column is not None:
            input_type = schema.field(self.column).dtype
        elif self.expr is not None:
            input_type = self.expr.output_type
        else:
            input_type = DataType.INT
        return self.cls.output_type(input_type)

    def __repr__(self) -> str:
        return f"AggregateSpec({self.output}={self.source})"


def _positional_options(function: str, output: str, args: Sequence[Any]) -> dict[str, Any]:
    if not args:
        return {}
    cls = AGGREGATES.get(function)
    params = [
        p.name
        for p in list(inspect.signature(cls.__init__).parameters.values())[1:]
        if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
    ]
    if len(args) > len(params):
        raise TransformError(
            f"aggregation {output!r}: {function} takes at most {len(params)} extra argument(s), got {len(args)}",
            details={"output": output, "function": function},
        )
    return dict(zip(params, args))


def _resolve_function(name: str, output: str) -> str:
    try:
        return AGGREGATES.canonical_name(name)
    except NotFoundError as exc:
        raise TransformError(f"aggregation {output!r}: {exc.message}", details={"output": output}) from exc


def parse_aggregation(output: str, spec: Any) -> AggregateSpec:
    """Parse one output definition (string, mapping, pair or callable)."""
    if not isinstance(output, str) or not output:
        raise TransformError("aggregation output names must be non-empty strings", details={"output": output})
    if isinstance(spec, AggregateSpec):
        return spec
    if callable(spec) and not isinstance(spec, str):
        return AggregateSpec(output, "custom", row_fn=spec, source=getattr(spec, "__name__", "<callable>"))
    if isinstance(spec, str):
        return _parse_string(output, spec)
    if isinstance(spec, Mapping):
        return _parse_mapping(output, spec)
    if isinstance(spec, (list, tuple)) and 1 <= len(spec) <= 2:
        function = _resolve_function(str(spec[0]), output)
        column = spec[1] if len(spec) == 2 else None
        if column == "*":
            column = None
        if column is None and function == "count":
            function = "count_all"
        return AggregateSpec(output, function, column=column, source=f"{spec[0]}({column or '*'})")
    raise TransformError(f"aggregation {output!r} has an unsupported definition {spec!r}", details={"output": output})
