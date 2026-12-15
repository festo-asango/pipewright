"""Top-N rows overall or per group."""

from __future__ import annotations

from typing import Any, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType
from .base import TableTransform, as_list, check_int
from .sort import parse_sort_keys, sort_key_function


@TRANSFORMS.register("top_n", aliases=("top", "top_k"))
class TopN(TableTransform):
    """Keep the first ``n`` rows of each group by an ordering.

    By default the ordering is descending (largest first), so
    ``TopN(3, by="revenue", group_by="region")`` keeps each region's three
    highest-revenue rows.  Output rows are ordered by group (first-seen) and
    then by rank.

    Options:
        n: rows to keep per group.
        by: sort key(s) (``"revenue"``, ``"revenue asc"``...).
        group_by: column(s) defining groups (default: the whole table).
        descending: default direction for ``by`` keys (default true).
        with_ties: also keep rows tied with the n-th row.
        rank_column: add the 1-based position within the group.
    """

    name = "top_n"

    def __init__(
        self,
        n: int,
        by: Any,
        group_by: str | Sequence[str] | None = None,
        descending: bool = True,
        with_ties: bool = False,
        rank_column: str | None = None,
    ) -> None:
        self.n = check_int(n, "n", minimum=0) or 0
        self.by = by
        self.group_by = as_list(group_by, "group_by")
        self.descending = bool(descending)
        self.keys = parse_sort_keys(by, self.descending)
        if not self.keys:
            raise TransformError("top_n needs at least one sort key in 'by'")
        self.with_ties = bool(with_ties)
        self.rank_column = rank_column

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.require(self.group_by)
        for key in self.keys:
            key.bind(input_schema)
        if self.rank_column:
            if self.rank_column in input_schema:
                raise TransformError(f"top_n rank_column {self.rank_column!r} already exists")
            return input_schema.append(Field(self.rank_column, DataType.INT, nullable=False))
        return input_schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        bound = [key.bind(table.schema) for key in self.keys]
        sort_key = sort_key_function(bound)
        getters = [key.value_getter() for key in bound]
        groups: dict[tuple, list[Row]] = {}
        for row in table.rows:
            groups.setdefault(tuple(hashable(row[c]) for c in self.group_by), []).append(row)
        rows: list[Row] = []
        for members in groups.values():
            ordered = sorted(members, key=sort_key)
            kept = ordered[: self.n]
            if self.with_ties and kept and len(ordered) > self.n:
                last = tuple(hashable(get(kept[-1])) for get in getters)
                for row in ordered[self.n :]:
                    if tuple(hashable(get(row)) for get in getters) != last:
                        break
                    kept.append(row)
            for position, row in enumerate(kept, start=1):
                if self.rank_column:
                    row = {**row, self.rank_column: position}
                rows.append(row)
        return Table(schema, rows, validate=False)
