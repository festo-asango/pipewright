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


@TRANSFORMS.register("sample")
class Sample(TableTransform):
    """Random sample of rows, optionally stratified.

    Exactly one of ``n`` and ``fraction`` must be given.  With ``stratify_by``
    the size applies per stratum: ``fraction`` keeps that share of each
    group (rounded, at least ``min_per_group``), ``n`` keeps up to ``n`` rows
    of each group.  Sampled rows keep their original relative order unless
    ``shuffle`` is true.

    Options:
        n: number of rows (per stratum when stratified).
        fraction: share of rows in ``[0, 1]`` (or above 1 with ``replace``).
        seed: random seed for reproducible samples.
        replace: sample with replacement.
        stratify_by: column(s) defining the strata.
        min_per_group: lower bound per stratum for fractional sampling.
        shuffle: return rows in random order.
    """

    name = "sample"

    def __init__(
        self,
        n: int | None = None,
        fraction: float | None = None,
        seed: int | None = None,
        replace: bool = False,
        stratify_by: str | Sequence[str] | None = None,
        min_per_group: int = 0,
        shuffle: bool = False,
    ) -> None:
        if (n is None) == (fraction is None):
            raise TransformError("sample needs exactly one of 'n' or 'fraction'")
        self.n = check_int(n, "n", minimum=0, allow_none=True)
        self.replace = bool(replace)
        if fraction is not None:
            if self.replace:
                if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or fraction < 0:
                    raise TransformError("sample 'fraction' must be a non-negative number", details={"fraction": fraction})
                fraction = float(fraction)
            else:
                fraction = check_fraction(fraction, "fraction")
        self.fraction = fraction
        self.seed = seed
        self.stratify_by = as_list(stratify_by, "stratify_by")
        self.min_per_group = check_int(min_per_group, "min_per_group", minimum=0)
        self.shuffle = bool(shuffle)

    def _size(self, population: int) -> int:
        if population == 0:
            return 0
        if self.n is not None:
            return self.n if self.replace else min(self.n, population)
        assert self.fraction is not None
        size = int(math.floor(population * self.fraction + 0.5))
        size = max(size, min(self.min_per_group or 0, population))
        return size if self.replace else min(size, population)

    def _draw(self, rng: random.Random, indices: list[int]) -> list[int]:
        size = self._size(len(indices))
        if size == 0 or not indices:
            return []
        if self.replace:
            return [rng.choice(indices) for _ in range(size)]
        return rng.sample(indices, size)

    def process(self, table: Table, ctx: Any = None) -> Table:
        rng = random.Random(self.seed)
        if self.stratify_by:
            table.schema.require(self.stratify_by)
            strata: dict[tuple, list[int]] = {}
            for index, row in enumerate(table.rows):
                strata.setdefault(tuple(hashable(row[c]) for c in self.stratify_by), []).append(index)
            chosen: list[int] = []
            for indices in strata.values():
                chosen.extend(self._draw(rng, indices))
        else:
            chosen = self._draw(rng, list(range(table.num_rows)))
        if self.shuffle:
            rng.shuffle(chosen)
        else:
            chosen.sort()
        rows: list[Row] = table.rows
        return Table(table.schema, [rows[i] for i in chosen], validate=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.require(self.stratify_by)
        return input_schema
