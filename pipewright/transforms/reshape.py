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

    def _output_name(self, value_column: str, pivot_value: Any) -> str:
        label = "null" if pivot_value is None else str(pivot_value)
        if self.sanitize_names:
            label = sanitize(label)
        if len(self.values) == 1:
            return label
        return f"{value_column}{self.separator}{label}"

    def _layout(self, pivot_values: Sequence[Any]) -> list[tuple[str, int, str]]:
        """``(value column, pivot value position, output name)`` per output column."""
        layout = [(v, i, self._output_name(v, pv)) for v in self.values for i, pv in enumerate(pivot_values)]
        if self.sanitize_names:
            # Sanitising can map distinct values ("a b", "a-b") to one name.
            names = dedupe_names(name for _, _, name in layout)
            layout = [(v, i, name) for (v, i, _), name in zip(layout, names)]
        return layout

    def _pivot_values(self, table: Table) -> list[Any]:
        if self.column_values is not None:
            return self.column_values
        seen: dict[Any, Any] = {}
        for row in table.rows:
            seen.setdefault(hashable(row[self.columns]), row[self.columns])
        return sorted(seen.values(), key=SortKey)

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema_in = table.schema
        schema_in.require([*self.index, self.columns, *self.values])
        pivot_values = self._pivot_values(table)
        wanted = {hashable(v): i for i, v in enumerate(pivot_values)}
        groups: dict[tuple, dict[str, Any]] = {}
        cells: dict[tuple, dict[tuple[str, int], Any]] = {}
        for row in table.rows:
            position = wanted.get(hashable(row[self.columns]))
            if position is None:
                continue
            key = tuple(hashable(row[c]) for c in self.index)
            if key not in groups:
                groups[key] = {c: row[c] for c in self.index}
                cells[key] = {}
            for value_column in self.values:
                accumulator = cells[key].get((value_column, position))
                if accumulator is None:
                    accumulator = cells[key][(value_column, position)] = make_accumulator(self._aggregates[value_column])
                accumulator.add(row[value_column])
        layout = self._layout(pivot_values)
        check_unique([*self.index, *(name for _, _, name in layout)], "pivot")
        rows: list[Row] = []
        for key, base in groups.items():
            row = dict(base)
            for value_column, position, name in layout:
                accumulator = cells[key].get((value_column, position))
                result = accumulator.result() if accumulator is not None else None
                row[name] = self.fill_value if result is None else result
            rows.append(row)
        fields = [schema_in.field(c) for c in self.index]
        for value_column, _, name in layout:
            hint = AGGREGATES.get(self._aggregates[value_column]).output_type(schema_in.field(value_column).dtype)
            fields.append(Field(name, infer_dtype((r[name] for r in rows), hint)))
        return Table(Schema(fields), rows, validate=False)

    def output_schema(self, input_schema: Schema) -> Schema | None:
        if self.column_values is None:
            return None  # output columns depend on the data
        input_schema.require([*self.index, self.columns, *self.values])
        fields = [input_schema.field(c) for c in self.index]
        for value_column, _, name in self._layout(self.column_values):
            dtype = AGGREGATES.get(self._aggregates[value_column]).output_type(input_schema.field(value_column).dtype)
            fields.append(Field(name, dtype))
        return Schema(fields)
