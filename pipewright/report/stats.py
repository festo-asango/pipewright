"""Basic per-column statistics for table summaries.

Statistics are computed in a single pass per column and depend on the
column type: numeric columns get mean, standard deviation, median and
quartiles; strings get length statistics; booleans get true/false counts.
Every column gets row, null and distinct counts, minimum and maximum (for
orderable values) and its most frequent values.
"""

from __future__ import annotations

import dataclasses
import decimal
import math
from collections import Counter
from typing import Any, Iterable

from ..core.aggregates import percentile
from ..core.table import Table, hashable
from ..core.types import DataType, compare_values, is_null, type_of


@dataclasses.dataclass
class ColumnStats:
    """Summary statistics of one column."""

    name: str
    dtype: DataType
    count: int = 0
    nulls: int = 0
    distinct: int = 0
    minimum: Any = None
    maximum: Any = None
    mean: float | None = None
    stddev: float | None = None
    median: float | None = None
    q1: float | None = None
    q3: float | None = None
    min_length: int | None = None
    max_length: int | None = None
    true_count: int | None = None
    top: list[tuple[Any, int]] = dataclasses.field(default_factory=list)

    @property
    def null_ratio(self) -> float:
        return self.nulls / self.count if self.count else 0.0

    @property
    def unique(self) -> bool:
        """True when every non-null value occurs once."""
        return self.count > self.nulls and self.distinct == self.count - self.nulls


def column_stats(values: Iterable[Any], name: str = "", dtype: DataType | None = None, *, top: int = 3) -> ColumnStats:
    """Compute :class:`ColumnStats` for ``values``.

    ``dtype`` defaults to the type of the first non-null value.  ``top``
    is the number of most frequent values to keep (ties keep first-seen order).
    """
    values = list(values)
    present = [v for v in values if not is_null(v)]
    if dtype is None or dtype in (DataType.ANY, DataType.NULL):
        dtype = type_of(present[0]) if present else DataType.NULL
    stats = ColumnStats(name, dtype, count=len(values), nulls=len(values) - len(present))
    counts: Counter[Any] = Counter()
    originals: dict[Any, Any] = {}
    for value in present:
        key = hashable(value)
        counts[key] += 1
        originals.setdefault(key, value)
    stats.distinct = len(counts)
    if top > 0:
        stats.top = [(originals[k], c) for k, c in counts.most_common(top)]
    orderable = [v for v in present if not isinstance(v, (list, dict, bytes))]
    if orderable:
        stats.minimum = min(orderable, key=_Ordered)
        stats.maximum = max(orderable, key=_Ordered)
    if dtype is DataType.BOOL:
        stats.true_count = sum(1 for v in present if v is True)
    elif dtype.is_numeric:
        _numeric(stats, [float(v) for v in present if isinstance(v, (int, float, decimal.Decimal)) and not isinstance(v, bool)])
    elif dtype is DataType.DURATION:
        _numeric(stats, [v.total_seconds() for v in present if hasattr(v, "total_seconds")])
    elif dtype is DataType.STRING:
        lengths = [len(v) for v in present if isinstance(v, str)]
        if lengths:
            stats.min_length, stats.max_length = min(lengths), max(lengths)
    return stats


class _Ordered:
    """Sort key using the core total order (mixed types never raise)."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __lt__(self, other: "_Ordered") -> bool:
        return compare_values(self.value, other.value) < 0


def _numeric(stats: ColumnStats, numbers: list[float]) -> None:
    finite = [n for n in numbers if math.isfinite(n)]
    if not finite:
        return
    n = len(finite)
    mean = math.fsum(finite) / n
    stats.mean = mean
    stats.stddev = math.sqrt(math.fsum((x - mean) ** 2 for x in finite) / (n - 1)) if n > 1 else None
    stats.median = percentile(finite, 0.5)
    stats.q1 = percentile(finite, 0.25)
    stats.q3 = percentile(finite, 0.75)


def table_stats(table: Table, *, top: int = 3) -> list[ColumnStats]:
    """Statistics for every column of ``table`` in schema order."""
    return [column_stats(table.column(f.name), f.name, f.dtype, top=top) for f in table.schema]
