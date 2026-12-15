"""Row slicing and random sampling."""

from __future__ import annotations

import math
import random
from typing import Any, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Schema
from ..core.table import Row, Table, hashable
from .base import TableTransform, as_list, check_fraction, check_int


@TRANSFORMS.register("limit", aliases=("head", "slice"))
class Limit(TableTransform):
    """Keep at most ``limit`` rows after skipping ``offset`` rows.

    Options:
        limit: maximum number of rows (``None`` keeps everything after the offset).
        offset: number of leading rows to skip.
        from_end: count from the end of the table instead (``tail`` behaviour).
    """

    name = "limit"

    def __init__(self, limit: int | None = None, offset: int = 0, from_end: bool = False) -> None:
        self.limit = check_int(limit, "limit", minimum=0, allow_none=True)
        self.offset = check_int(offset, "offset", minimum=0)
        self.from_end = bool(from_end)
        if self.limit is None and not self.offset:
            raise TransformError("limit needs 'limit' and/or 'offset'")

    def _bounds(self, total: int) -> tuple[int, int]:
        offset = self.offset or 0
        if self.from_end:
            stop = max(total - offset, 0)
            start = 0 if self.limit is None else max(stop - self.limit, 0)
            return start, stop
        start = min(offset, total)
        stop = total if self.limit is None else min(start + self.limit, total)
        return start, stop

    def process(self, table: Table, ctx: Any = None) -> Table:
        start, stop = self._bounds(table.num_rows)
        return table.slice(start, stop)

    def output_schema(self, input_schema: Schema) -> Schema:
        return input_schema
