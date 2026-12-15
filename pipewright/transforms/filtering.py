"""Row filtering."""

from __future__ import annotations

from typing import Any

from ..core.registry import TRANSFORMS
from ..core.schema import Schema
from ..core.table import Table
from .base import TableTransform, check_choice, incr_metric
from .exprs import RowExpr, resolve, truthy


@TRANSFORMS.register("filter", aliases=("where",))
class Filter(TableTransform):
    """Keep (or drop) the rows matching a condition.

    ``where`` is an expression string such as ``"amount > 100 and region = 'EU'"``
    or a callable taking a row dict.  A null condition result counts as false,
    so with ``mode="drop"`` rows whose condition is null are kept unless
    ``null_as`` is set to true.

    Options:
        where: condition expression or callable.
        mode: ``"keep"`` (default) keeps matching rows, ``"drop"`` removes them.
        null_as: truth value used when the condition evaluates to null.
    """

    name = "filter"

    def __init__(self, where: Any, mode: str = "keep", null_as: bool = False) -> None:
        self.where = resolve(where, option="where")
        self.mode = check_choice(mode, ("keep", "drop"), "mode")
        self.null_as = bool(null_as)

    def process(self, table: Table, ctx: Any = None) -> Table:
        condition: RowExpr = self.where.bind(table.schema)
        keep_matches = self.mode == "keep"
        kept = []
        for index, row in enumerate(table.rows):
            value = condition.evaluate(row, index)
            matched = self.null_as if value is None else truthy(value)
            if matched == keep_matches:
                kept.append(row)
        incr_metric(ctx, f"transform.{self.label}.rows_removed", table.num_rows - len(kept))
        return Table(table.schema, kept, validate=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        self.where.bind(input_schema)
        return input_schema
