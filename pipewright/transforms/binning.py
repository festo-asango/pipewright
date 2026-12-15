"""Discretising numeric columns into bins."""

from __future__ import annotations

import bisect
import math
from typing import Any, Sequence

from ..core.aggregates import percentile
from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table
from ..core.types import NUMERIC_TYPES, DataType, is_null
from .base import TableTransform, check_choice, check_int
from .columns import require_dtype


def equal_width_edges(values: Sequence[float], bins: int) -> list[float]:
    """``bins + 1`` evenly spaced edges spanning the values."""
    low, high = min(values), max(values)
    if low == high:
        return [low, high]
    step = (high - low) / bins
    return [low + i * step for i in range(bins)] + [high]


def quantile_edges(values: Sequence[float], bins: int) -> list[float]:
    """Edges at the ``1/bins`` quantiles; duplicate edges are merged."""
    edges = [percentile(values, i / bins) for i in range(bins + 1)]
    unique: list[float] = []
    for edge in edges:
        if edge is not None and (not unique or edge > unique[-1]):
            unique.append(edge)
    return unique if len(unique) > 1 else [min(values), max(values)]


def _format_edge(value: float, precision: int) -> str:
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    rounded = round(value, precision)
    return str(int(rounded)) if float(rounded).is_integer() else f"{rounded:.{precision}f}".rstrip("0")


@TRANSFORMS.register("bin", aliases=("cut", "bucketize"))
class Bin(TableTransform):
    """Assign each value of a numeric column to a bin.

    Methods:

    * ``equal_width``: ``bins`` intervals of equal width between min and max;
    * ``quantile``: ``bins`` intervals holding roughly equal numbers of rows;
    * ``edges``: explicit, increasing ``edges`` (``-inf``/``inf`` allowed).

    Intervals are right-closed (``(a, b]``) by default; ``right=false``
    makes them left-closed (``[a, b)``).  The outermost edge is always
    inclusive so the minimum and maximum fall inside a bin.  Values outside
    every bin become null, or are clamped into the first/last bin with
    ``clamp``.

    Options:
        column: numeric column to bin.
        output: result column (default ``<column>_bin``).
        method / bins / edges: see above.
        labels: one label per bin; default labels are interval strings such
            as ``"(10, 20]"``, or bin indexes with ``labels="index"``.
        right: right-closed intervals.
        clamp: put out-of-range values in the nearest bin.
        precision: decimals used in automatic interval labels.
    """

    name = "bin"

    def __init__(
        self,
        column: str,
        method: str = "equal_width",
        bins: int | None = None,
        edges: Sequence[float] | None = None,
        labels: Sequence[Any] | str | None = None,
        output: str | None = None,
        right: bool = True,
        clamp: bool = False,
        precision: int = 3,
    ) -> None:
        self.column = column
        self.method = check_choice(method, ("equal_width", "quantile", "edges"), "method")
        self.bins = check_int(bins, "bins", minimum=1, allow_none=True)
        if self.method == "edges":
            if not edges or len(edges) < 2:
                raise TransformError("bin method 'edges' needs at least two edges")
            parsed = [float(e) for e in edges]
            if any(b <= a for a, b in zip(parsed, parsed[1:])):
                raise TransformError("bin edges must be strictly increasing", details={"edges": list(edges)})
            self.edges: list[float] | None = parsed
        else:
            if self.bins is None:
                raise TransformError(f"bin method {self.method!r} needs 'bins'")
            if edges is not None:
                raise TransformError("bin 'edges' only applies to method 'edges'")
            self.edges = None
        self.labels = labels
        if isinstance(labels, str) and labels != "index":
            raise TransformError("bin 'labels' must be a list or the string 'index'")
        expected = len(self.edges) - 1 if self.edges else self.bins
        if isinstance(labels, (list, tuple)) and self.method != "quantile" and len(labels) != expected:
            raise TransformError(f"bin needs {expected} labels, got {len(labels)}")
        self.output = output or f"{column}_bin"
        self.right = bool(right)
        self.clamp = bool(clamp)
        self.precision = check_int(precision, "precision", minimum=0) or 0

    def _label_type(self) -> DataType:
        if self.labels == "index":
            return DataType.INT
        if isinstance(self.labels, (list, tuple)):
            types = {type(label) for label in self.labels}
            if types <= {int}:
                return DataType.INT
            return DataType.STRING if types <= {str} else DataType.ANY
        return DataType.STRING

    def output_schema(self, input_schema: Schema) -> Schema:
        require_dtype(input_schema, self.column, NUMERIC_TYPES | {DataType.BOOL}, "bin")
        return input_schema.replace(Field(self.output, self._label_type()))

    def compute_edges(self, values: Sequence[float]) -> list[float]:
        if self.edges is not None:
            return self.edges
        if not values:
            return []
        assert self.bins is not None
        return equal_width_edges(values, self.bins) if self.method == "equal_width" else quantile_edges(values, self.bins)

    def labels_for(self, edges: Sequence[float]) -> list[Any]:
        count = len(edges) - 1
        if self.labels == "index":
            return list(range(count))
        if isinstance(self.labels, (list, tuple)):
            if len(self.labels) != count:
                raise TransformError(
                    f"bin produced {count} bins (duplicate quantile edges were merged) but {len(self.labels)} labels were given"
                )
            return list(self.labels)
        result = []
        for i, (low, high) in enumerate(zip(edges, edges[1:])):
            a, b = _format_edge(low, self.precision), _format_edge(high, self.precision)
            if self.right:
                result.append(f"{'[' if i == 0 else '('}{a}, {b}]")
            else:
                result.append(f"[{a}, {b}{']' if i == count - 1 else ')'}")
        return result

    def locate(self, value: float, edges: Sequence[float]) -> int | None:
        """Index of the bin containing ``value`` (``None`` if outside)."""
        count = len(edges) - 1
        if value < edges[0] or value > edges[-1]:
            if not self.clamp:
                return None
            return 0 if value < edges[0] else count - 1
        if self.right:
            index = bisect.bisect_left(edges, value) - 1
            return max(index, 0)
        index = bisect.bisect_right(edges, value) - 1
        return min(index, count - 1)

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        numbers = [float(row[self.column]) for row in table.rows if not is_null(row[self.column])]
        edges = self.compute_edges(numbers)
        labels = self.labels_for(edges) if edges else []
        names = schema.names
        rows: list[Row] = []
        for row in table.rows:
            value = row[self.column]
            out = dict(row)
            index = None if is_null(value) or not edges else self.locate(float(value), edges)
            out[self.output] = None if index is None else labels[index]
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)
