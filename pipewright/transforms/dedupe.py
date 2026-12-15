"""Duplicate removal."""

from __future__ import annotations

from typing import Any, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType
from .base import TableTransform, check_choice, incr_metric
from .columns import SelectorSpec, select_columns
from .sort import parse_sort_keys, sort_key_function, sort_rows


class _KeyBuilder:
    """Builds hashable duplicate-detection keys with optional normalisation."""

    def __init__(self, columns: Sequence[str], ignore_case: bool, trim: bool) -> None:
        self.columns = list(columns)
        self.ignore_case = ignore_case
        self.trim = trim

    def __call__(self, row: Row) -> tuple:
        return tuple(self._normalise(row[c]) for c in self.columns)

    def _normalise(self, value: Any) -> Any:
        if isinstance(value, str):
            if self.trim:
                value = value.strip()
            if self.ignore_case:
                value = value.casefold()
            return value
        return hashable(value)


@TRANSFORMS.register("dedupe", aliases=("deduplicate", "drop_duplicates"))
class Dedupe(TableTransform):
    """Remove rows that share the same key.

    Options:
        by: selection spec of key columns (default: all columns).
        keep: ``"first"`` (default), ``"last"`` or ``"none"`` (drop every row
            whose key occurs more than once).
        order_by: sort keys deciding which row is first/last inside each
            duplicate group (e.g. ``"updated_at desc"`` keeps the newest);
            the output keeps the original row order.
        ignore_case: compare string keys case-insensitively.
        trim: ignore leading/trailing whitespace in string keys.
        count_column: add a column with the number of rows sharing the key.
    """

    name = "dedupe"

    def __init__(
        self,
        by: SelectorSpec = None,
        keep: str = "first",
        order_by: Any = None,
        ignore_case: bool = False,
        trim: bool = False,
        count_column: str | None = None,
    ) -> None:
        self.by = by
        self.keep = check_choice(keep, ("first", "last", "none"), "keep")
        self.order_by = order_by
        self._order = parse_sort_keys(order_by)
        self.ignore_case = bool(ignore_case)
        self.trim = bool(trim)
        self.count_column = count_column
        if self._order and self.keep == "none":
            raise TransformError("dedupe 'order_by' has no effect with keep='none'")

    def key_columns(self, schema: Schema) -> list[str]:
        return select_columns(schema, self.by, default_all=True, allow_empty=False)

    def process(self, table: Table, ctx: Any = None) -> Table:
        columns = self.key_columns(table.schema)
        key_of = _KeyBuilder(columns, self.ignore_case, self.trim)
        if self.count_column and self.count_column in table.schema:
            raise TransformError(f"dedupe count_column {self.count_column!r} already exists")
        rows = table.rows
        order: Sequence[int] = range(len(rows))
        if self._order:
            row_key = sort_key_function([spec.bind(table.schema) for spec in self._order])
            order = sorted(order, key=lambda i: row_key(rows[i]))
        counts: dict[tuple, int] = {}
        chosen: dict[tuple, int] = {}
        for index in order:
            key = key_of(rows[index])
            counts[key] = counts.get(key, 0) + 1
            if self.keep == "last" or key not in chosen:
                chosen[key] = index
        if self.keep == "none":
            kept = sorted(index for key, index in chosen.items() if counts[key] == 1)
        else:
            kept = sorted(chosen.values())
        survivors = [rows[i] for i in kept]
        incr_metric(ctx, f"transform.{self.label}.duplicates_removed", table.num_rows - len(survivors))
        if not self.count_column:
            return Table(table.schema, survivors, validate=False)
        schema = self.output_schema(table.schema)
        counted = []
        for row in survivors:
            new_row = dict(row)
            new_row[self.count_column] = counts[key_of(row)]
            counted.append(new_row)
        return Table(schema, counted, validate=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        self.key_columns(input_schema)
        if self.count_column:
            return input_schema.append(Field(self.count_column, DataType.INT, nullable=False))
        return input_schema


@TRANSFORMS.register("distinct", aliases=("unique",))
class Distinct(TableTransform):
    """Distinct rows, optionally over a projection of the columns.

    Unlike :class:`Dedupe`, giving ``columns`` projects the output to those
    columns (SQL ``SELECT DISTINCT a, b``).

    Options:
        columns: selection spec; the output has only these columns.
        sort: sort the distinct rows by all output columns.
    """

    name = "distinct"

    def __init__(self, columns: SelectorSpec = None, sort: bool = False) -> None:
        self.columns = columns
        self.sort = bool(sort)

    def _columns(self, schema: Schema) -> list[str]:
        return select_columns(schema, self.columns, default_all=True, allow_empty=False)

    def process(self, table: Table, ctx: Any = None) -> Table:
        names = self._columns(table.schema)
        schema = table.schema.select(names)
        seen: set[tuple] = set()
        rows: list[Row] = []
        projecting = names != table.columns
        for row in table.rows:
            key = tuple(hashable(row[n]) for n in names)
            if key in seen:
                continue
            seen.add(key)
            rows.append({n: row[n] for n in names} if projecting else row)
        if self.sort:
            rows = sort_rows(rows, parse_sort_keys(names))
        incr_metric(ctx, f"transform.{self.label}.duplicates_removed", table.num_rows - len(rows))
        return Table(schema, rows, validate=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        return input_schema.select(self._columns(input_schema))
