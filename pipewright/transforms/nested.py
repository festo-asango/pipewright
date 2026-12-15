"""Nested data: exploding lists, splitting strings, flattening/nesting maps, parsing JSON."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table
from ..core.types import DataType, is_null
from .base import TableTransform, as_list, check_choice, check_int, infer_dtype
from .columns import SelectorSpec, select_columns
from .naming import check_unique


def _as_items(value: Any) -> list[Any] | None:
    """List view of a cell for exploding (``None`` for nulls)."""
    if is_null(value):
        return None
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    if isinstance(value, dict):
        return [{"key": k, "value": v} for k, v in value.items()]
    return [value]


@TRANSFORMS.register("explode", aliases=("unnest",))
class Explode(TableTransform):
    """Turn each element of list column(s) into its own row.

    Several columns are exploded in lock-step (element ``i`` of each list
    goes to the same row); lists of different lengths are padded with nulls
    or rejected depending on ``mismatch``.  Maps explode into
    ``{"key": ..., "value": ...}`` entries.

    Options:
        columns: list column(s) to explode.
        keep_empty: emit one row with null for null or empty lists (default
            true); otherwise such rows are dropped.
        index_column: add the element position (0-based).
        mismatch: ``pad`` (default) or ``error`` for unequal list lengths.
    """

    name = "explode"

    def __init__(
        self,
        columns: str | Sequence[str],
        keep_empty: bool = True,
        index_column: str | None = None,
        mismatch: str = "pad",
    ) -> None:
        self.columns = as_list(columns, "columns", allow_empty=False)
        self.keep_empty = bool(keep_empty)
        self.index_column = index_column
        self.mismatch = check_choice(mismatch, ("pad", "error"), "mismatch")

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.require(self.columns)
        schema = Schema(f.with_type(DataType.ANY).with_nullable(True) if f.name in self.columns else f for f in input_schema)
        if self.index_column:
            if self.index_column in schema:
                raise TransformError(f"explode index_column {self.index_column!r} already exists")
            schema = schema.append(Field(self.index_column, DataType.INT))
        return schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        rows: list[Row] = []
        for row_index, row in enumerate(table.rows):
            lists = [_as_items(row[c]) for c in self.columns]
            lengths = {len(items) for items in lists if items is not None}
            if len(lengths) > 1 and self.mismatch == "error":
                raise TransformError(
                    f"explode: lists in {self.columns} have different lengths on row {row_index}",
                    details={"row": row_index, "lengths": sorted(lengths)},
                )
            count = max(lengths, default=0)
            if count == 0:
                if self.keep_empty:
                    out = dict(row)
                    out.update({c: None for c in self.columns})
                    if self.index_column:
                        out[self.index_column] = None
                    rows.append(out)
                continue
            for position in range(count):
                out = dict(row)
                for column, items in zip(self.columns, lists):
                    out[column] = items[position] if items is not None and position < len(items) else None
                if self.index_column:
                    out[self.index_column] = position
                rows.append(out)
        fields = []
        for field in schema:
            if field.name in self.columns:
                field = field.with_type(infer_dtype(r[field.name] for r in rows))
            fields.append(field)
        return Table(Schema(fields), rows, validate=False)
