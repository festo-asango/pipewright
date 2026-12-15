"""Grouping and aggregation."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.aggregates import Accumulator
from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, is_null
from .aggspec import AggregateSpec, parse_aggregations
from .base import TableTransform, as_list, check_choice, infer_dtype
from .exprs import resolve
from .naming import check_unique
from .sort import parse_sort_keys, sort_rows


class _Group:
    """Key values plus one accumulator per aggregation."""

    __slots__ = ("values", "accumulators")

    def __init__(self, values: tuple, specs: Sequence[AggregateSpec]) -> None:
        self.values = values
        self.accumulators: list[Accumulator] = [spec.new_accumulator() for spec in specs]

    def merge(self, other: "_Group") -> None:
        for mine, theirs in zip(self.accumulators, other.accumulators):
            mine.merge(theirs)


@TRANSFORMS.register("aggregate", aliases=("group_by", "groupby", "summarize"))
class Aggregate(TableTransform):
    """Group rows by key columns and compute named aggregations.

    Example::

        Aggregate(
            {"total": "sum(amount)", "n": "count(*)", "p90": "percentile(latency, 0.9)"},
            by=["region", "product"],
            having="n >= 10",
            rollup=True,
        )

    Without ``by`` the whole table forms one group (an empty input still
    yields one row, as in SQL).  Groups appear in first-seen order unless
    ``sort`` is set.

    Options:
        aggregations: mapping of output column -> definition (see
            :mod:`pipewright.transforms.aggspec`).
        by: key column(s).
        having: condition on the output row (may use aggregation outputs).
        rollup: add subtotal rows for every key prefix plus a grand total;
            rolled-up key columns are null (or ``rollup_label``).
        rollup_label: placeholder written into rolled-up string key columns.
        grouping_column: name of an int column giving the number of
            rolled-up key columns (0 for detail rows).
        null_keys: ``keep`` (default; null is a group of its own) or ``drop``.
        sort: sort output rows by the key columns.
    """

    name = "aggregate"

    def __init__(
        self,
        aggregations: Mapping[str, Any] | Sequence[str],
        by: str | Sequence[str] | None = None,
        having: Any = None,
        rollup: bool = False,
        rollup_label: str | None = None,
        grouping_column: str | None = None,
        null_keys: str = "keep",
        sort: bool = False,
    ) -> None:
        self.aggregations = aggregations
        self.specs = parse_aggregations(aggregations)
        self.by = as_list(by, "by")
        self.having = resolve(having, option="having") if having is not None else None
        self.rollup = bool(rollup)
        if (rollup_label is not None or grouping_column) and not self.rollup:
            raise TransformError("aggregate 'rollup_label' and 'grouping_column' require rollup=true")
        if self.rollup and not self.by:
            raise TransformError("aggregate rollup needs at least one 'by' column")
        self.rollup_label = rollup_label
        self.grouping_column = grouping_column
        self.null_keys = check_choice(null_keys, ("keep", "drop"), "null_keys")
        self.sort = bool(sort)
        check_unique([*self.by, *(s.output for s in self.specs), *([grouping_column] if grouping_column else [])], "aggregate")

    # -- schema -----------------------------------------------------------

    def output_schema(self, input_schema: Schema) -> Schema:
        fields: list[Field] = []
        for key in self.by:
            field = input_schema.field(key)
            if self.rollup:
                field = field.with_nullable(True)
                if self.rollup_label is not None and field.dtype not in (DataType.STRING, DataType.ANY):
                    field = field.with_type(DataType.ANY)
            fields.append(field)
        for spec in self.specs:
            bound = spec.bind(input_schema)
            fields.append(Field(spec.output, bound.output_type(input_schema)))
        if self.grouping_column:
            fields.append(Field(self.grouping_column, DataType.INT, nullable=False))
        schema = Schema(fields)
        if self.having is not None:
            self.having.bind(schema)
        return schema

    # -- execution --------------------------------------------------------

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        specs = [spec.bind(table.schema) for spec in self.specs]
        groups = self._accumulate(table, specs)
        if self.rollup:
            rows = self._rollup_rows(groups, specs)
        else:
            rows = [self._row(group, 0) for group in groups.values()]
        if self.sort and self.by:
            rows = sort_rows(rows, parse_sort_keys(self.by, nulls="last"))
        schema = self._refine(schema, rows)
        if self.having is not None:
            having = self.having.bind(schema)
            rows = [row for index, row in enumerate(rows) if having.test(row, index)]
        return Table(schema, rows, validate=False)

    def _accumulate(self, table: Table, specs: Sequence[AggregateSpec]) -> dict[tuple, _Group]:
        groups: dict[tuple, _Group] = {}
        by = self.by
        if not by:
            groups[()] = _Group((), specs)
        drop_nulls = self.null_keys == "drop"
        for index, row in enumerate(table.rows):
            values = tuple(row[k] for k in by)
            if drop_nulls and any(is_null(v) for v in values):
                continue
            key = tuple(hashable(v) for v in values)
            group = groups.get(key)
            if group is None:
                group = groups[key] = _Group(values, specs)
            for spec, accumulator in zip(specs, group.accumulators):
                if spec.accepts(row, index):
                    accumulator.add(spec.value(row, index))
        return groups

    def _row(self, group: _Group, rolled_up: int) -> Row:
        row: Row = {}
        kept = len(self.by) - rolled_up
        for position, key in enumerate(self.by):
            if position < kept:
                row[key] = group.values[position]
            else:
                row[key] = self.rollup_label
        for spec, accumulator in zip(self.specs, group.accumulators):
            row[spec.output] = accumulator.result()
        if self.grouping_column:
            row[self.grouping_column] = rolled_up
        return row

    def _rollup_rows(self, detail: dict[tuple, _Group], specs: Sequence[AggregateSpec]) -> list[Row]:
        """Detail rows, each prefix's subtotal after its children, grand total last."""
        depth = len(self.by)
        levels: list[dict[tuple, _Group]] = [dict() for _ in range(depth)] + [detail]
        children: list[dict[tuple, list[tuple]]] = [dict() for _ in range(depth)]
        for level in range(depth - 1, -1, -1):
            for key, group in levels[level + 1].items():
                parent_key = key[:level]
                parent = levels[level].get(parent_key)
                if parent is None:
                    parent = levels[level][parent_key] = _Group(group.values[:level], specs)
                    children[level][parent_key] = []
                parent.merge(group)
                children[level][parent_key].append(key)
        if not levels[0]:
            levels[0][()] = _Group((), specs)
            children[0][()] = []
        rows: list[Row] = []

        def emit(level: int, key: tuple) -> None:
            if level == depth:
                rows.append(self._row(levels[depth][key], 0))
                return
            for child in children[level].get(key, []):
                emit(level + 1, child)
            rows.append(self._row(levels[level][key], depth - level))

        emit(0, ())
        return rows

    def _refine(self, schema: Schema, rows: list[Row]) -> Schema:
        """Replace ``any`` aggregation types with types inferred from results."""
        fields = []
        outputs = {spec.output for spec in self.specs}
        for field in schema:
            if field.name in outputs and field.dtype is DataType.ANY:
                field = field.with_type(infer_dtype(row[field.name] for row in rows))
            fields.append(field)
        return Schema(fields)


@TRANSFORMS.register("count_by", aliases=("value_counts",))
class CountBy(TableTransform):
    """Count rows per distinct combination of key columns.

    Options:
        by: key column(s).
        output: name of the count column (default ``count``).
        sort: ``count`` (default; most frequent first), ``keys`` or ``none``.
        normalize: emit shares of the total instead of counts.
    """

    name = "count_by"

    def __init__(self, by: str | Sequence[str], output: str = "count", sort: str = "count", normalize: bool = False) -> None:
        self.by = as_list(by, "by", allow_empty=False)
        self.output = output
        self.sort = check_choice(sort, ("count", "keys", "none"), "sort")
        self.normalize = bool(normalize)
        if output in self.by:
            raise TransformError(f"count_by output {output!r} clashes with a key column")

    def output_schema(self, input_schema: Schema) -> Schema:
        dtype = DataType.FLOAT if self.normalize else DataType.INT
        return Schema([*(input_schema.field(k) for k in self.by), Field(self.output, dtype, nullable=False)])

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        groups = table.group_rows(self.by)
        total = table.num_rows
        rows: list[Row] = []
        for members in groups.values():
            row = {k: members[0][k] for k in self.by}
            row[self.output] = len(members) / total if self.normalize else len(members)
            rows.append(row)
        if self.sort == "count":
            rows = sort_rows(rows, parse_sort_keys(self.output, descending=True))
        elif self.sort == "keys":
            rows = sort_rows(rows, parse_sort_keys(self.by))
        return Table(schema, rows, validate=False)
