"""Numeric transforms: scaling, rounding, clipping, one-hot encoding and percentile ranks."""

from __future__ import annotations

import decimal
import functools
import math
from typing import Any, Callable, Sequence

from ..core.aggregates import make_accumulator, percentile
from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import NUMERIC_TYPES, DataType, SortKey, compare_values, is_null
from .base import TableTransform, as_list, check_choice, check_fraction, check_int
from .columns import SelectorSpec, require_dtype, select_columns
from .naming import check_unique, sanitize


class _NumericColumns(TableTransform):
    """Shared selection and in-place/suffixed output of numeric columns."""

    columns: SelectorSpec
    suffix: str | None

    def targets(self, schema: Schema) -> list[str]:
        if self.columns is None:
            names = [f.name for f in schema if f.dtype in NUMERIC_TYPES]
        else:
            names = select_columns(schema, self.columns, allow_empty=False)
        for name in names:
            require_dtype(schema, name, NUMERIC_TYPES, self.label)
        return names

    def result_type(self, input_type: DataType) -> DataType:
        return DataType.FLOAT

    def output_schema(self, input_schema: Schema) -> Schema:
        schema = input_schema
        for name in self.targets(input_schema):
            field = input_schema.field(name)
            dtype = self.result_type(field.dtype)
            target = f"{name}{self.suffix}" if self.suffix else name
            schema = schema.replace(field.with_name(target).with_type(dtype))
        return schema

    def _map(self, table: Table, functions: dict[str, Callable[[Any], Any]]) -> Table:
        schema = self.output_schema(table.schema)
        names = schema.names
        rows: list[Row] = []
        for row in table.rows:
            out = dict(row)
            for name, fn in functions.items():
                value = row[name]
                out[f"{name}{self.suffix}" if self.suffix else name] = None if is_null(value) else fn(value)
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)


@TRANSFORMS.register("scale", aliases=("standardize",))
class Scale(_NumericColumns):
    """Rescale numeric columns.

    Methods:

    * ``zscore``: ``(x - mean) / stddev`` (sample standard deviation);
    * ``minmax``: linear map of ``[min, max]`` onto ``feature_range``;
    * ``robust``: ``(x - median) / IQR``;
    * ``maxabs``: ``x / max(|x|)``.

    Constant columns scale to 0 (or the lower end of ``feature_range``).
    Statistics are computed per ``partition_by`` group when given.
    """

    name = "scale"

    def __init__(
        self,
        columns: SelectorSpec = None,
        method: str = "zscore",
        feature_range: Sequence[float] = (0.0, 1.0),
        partition_by: str | Sequence[str] | None = None,
        suffix: str | None = None,
    ) -> None:
        self.columns = columns
        self.method = check_choice(method, ("zscore", "minmax", "robust", "maxabs"), "method")
        if len(feature_range) != 2 or feature_range[0] >= feature_range[1]:
            raise TransformError("scale 'feature_range' must be an increasing pair", details={"range": list(feature_range)})
        self.feature_range = (float(feature_range[0]), float(feature_range[1]))
        self.partition_by = as_list(partition_by, "partition_by")
        self.suffix = suffix

    def _scaler(self, values: list[float]) -> Callable[[Any], float]:
        if not values:
            return float
        if self.method == "zscore":
            mean = math.fsum(values) / len(values)
            std = make_accumulator("stddev").add_many(values).result() or 0.0
            return lambda x: (float(x) - mean) / std if std else 0.0
        if self.method == "minmax":
            low, high = min(values), max(values)
            a, b = self.feature_range
            return lambda x: a + (float(x) - low) * (b - a) / (high - low) if high > low else a
        if self.method == "robust":
            median = percentile(values, 0.5) or 0.0
            iqr = (percentile(values, 0.75) or 0.0) - (percentile(values, 0.25) or 0.0)
            return lambda x: (float(x) - median) / iqr if iqr else 0.0
        peak = max(abs(v) for v in values)
        return lambda x: float(x) / peak if peak else 0.0

    def process(self, table: Table, ctx: Any = None) -> Table:
        targets = self.targets(table.schema)
        table.schema.require(self.partition_by)
        if not self.partition_by:
            functions = {
                name: self._scaler([float(r[name]) for r in table.rows if not is_null(r[name])]) for name in targets
            }
            return self._map(table, functions)
        groups: dict[tuple, list[int]] = {}
        for index, row in enumerate(table.rows):
            groups.setdefault(tuple(hashable(row[c]) for c in self.partition_by), []).append(index)
        scaled: dict[str, list[Any]] = {name: [None] * table.num_rows for name in targets}
        for indices in groups.values():
            for name in targets:
                values = [table.rows[i][name] for i in indices]
                scaler = self._scaler([float(v) for v in values if not is_null(v)])
                for i, value in zip(indices, values):
                    scaled[name][i] = None if is_null(value) else scaler(value)
        schema = self.output_schema(table.schema)
        names = schema.names
        rows = []
        for index, row in enumerate(table.rows):
            out = dict(row)
            for name, values in scaled.items():
                out[f"{name}{self.suffix}" if self.suffix else name] = values[index]
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)


_ROUNDING = {
    "half_even": decimal.ROUND_HALF_EVEN,
    "half_up": decimal.ROUND_HALF_UP,
    "half_down": decimal.ROUND_HALF_DOWN,
    "floor": decimal.ROUND_FLOOR,
    "ceil": decimal.ROUND_CEILING,
    "down": decimal.ROUND_DOWN,
    "up": decimal.ROUND_UP,
}


def round_value(value: Any, digits: int, mode: str, multiple: float | None) -> Any:
    """Round ``value`` to ``digits`` decimals (or to a ``multiple``) using ``mode``."""
    if isinstance(value, float) and (math.isinf(value) or math.isnan(value)):
        return value
    number = value if isinstance(value, decimal.Decimal) else decimal.Decimal(repr(value) if isinstance(value, float) else value)
    if multiple:
        step = decimal.Decimal(repr(float(multiple)))
        result = (number / step).quantize(decimal.Decimal(1), rounding=_ROUNDING[mode]) * step
    else:
        result = number.quantize(decimal.Decimal(1).scaleb(-digits), rounding=_ROUNDING[mode])
    if isinstance(value, decimal.Decimal):
        return result
    if isinstance(value, int) and not isinstance(value, bool) and (digits <= 0 or multiple):
        return int(result)
    return float(result)


@TRANSFORMS.register("round")
class Round(_NumericColumns):
    """Round numeric columns.

    Options:
        digits: decimal places (negative values round to tens, hundreds...).
        mode: ``half_even`` (default, banker's rounding), ``half_up``,
            ``half_down``, ``floor``, ``ceil``, ``down`` (towards zero), ``up``.
        multiple: round to the nearest multiple of this number instead.
    """

    name = "round"

    def __init__(
        self,
        columns: SelectorSpec = None,
        digits: int = 0,
        mode: str = "half_even",
        multiple: float | None = None,
        suffix: str | None = None,
    ) -> None:
        self.columns = columns
        self.digits = check_int(digits, "digits", minimum=None) or 0
        self.mode = check_choice(mode, _ROUNDING, "mode")
        if multiple is not None and (isinstance(multiple, bool) or not isinstance(multiple, (int, float)) or multiple <= 0):
            raise TransformError("round 'multiple' must be a positive number", details={"multiple": multiple})
        self.multiple = multiple
        self.suffix = suffix

    def result_type(self, input_type: DataType) -> DataType:
        if input_type is DataType.INT and self.digits > 0 and not self.multiple:
            return DataType.INT
        return input_type if input_type in NUMERIC_TYPES else DataType.FLOAT

    def process(self, table: Table, ctx: Any = None) -> Table:
        def fn(value: Any) -> Any:
            return round_value(value, self.digits, self.mode, self.multiple)

        return self._map(table, {name: fn for name in self.targets(table.schema)})


@TRANSFORMS.register("clip", aliases=("clamp", "winsorize"))
class Clip(_NumericColumns):
    """Limit values to ``[lower, upper]``.

    Bounds may be absolute (``lower``/``upper``) or quantiles of each column
    (``lower_quantile``/``upper_quantile``, e.g. 0.01 and 0.99 for
    winsorising).
    """

    name = "clip"

    def __init__(
        self,
        columns: SelectorSpec = None,
        lower: float | None = None,
        upper: float | None = None,
        lower_quantile: float | None = None,
        upper_quantile: float | None = None,
        suffix: str | None = None,
    ) -> None:
        if lower is not None and lower_quantile is not None or upper is not None and upper_quantile is not None:
            raise TransformError("clip takes an absolute bound or a quantile bound per side, not both")
        if all(b is None for b in (lower, upper, lower_quantile, upper_quantile)):
            raise TransformError("clip needs at least one bound")
        if lower is not None and upper is not None and lower > upper:
            raise TransformError("clip 'lower' must not exceed 'upper'")
        self.columns = columns
        self.lower, self.upper = lower, upper
        self.lower_quantile = check_fraction(lower_quantile, "lower_quantile") if lower_quantile is not None else None
        self.upper_quantile = check_fraction(upper_quantile, "upper_quantile") if upper_quantile is not None else None
        self.suffix = suffix

    def result_type(self, input_type: DataType) -> DataType:
        return input_type

    def _bounds(self, values: list[Any]) -> tuple[Any, Any]:
        low, high = self.lower, self.upper
        if self.lower_quantile is not None:
            low = percentile(values, self.lower_quantile)
        if self.upper_quantile is not None:
            high = percentile(values, self.upper_quantile)
        return low, high

    def process(self, table: Table, ctx: Any = None) -> Table:
        functions: dict[str, Callable[[Any], Any]] = {}
        for name in self.targets(table.schema):
            low, high = self._bounds([r[name] for r in table.rows if not is_null(r[name])])
            functions[name] = functools.partial(_clip, low=low, high=high)
        return self._map(table, functions)


def _clip(value: Any, low: Any, high: Any) -> Any:
    """Clamp ``value``; integer values stay integers within the bounds."""
    is_int = isinstance(value, int) and not isinstance(value, bool)
    if low is not None and compare_values(value, low) < 0:
        return math.ceil(low) if is_int else type(value)(low) if isinstance(value, float) else low
    if high is not None and compare_values(value, high) > 0:
        return math.floor(high) if is_int else type(value)(high) if isinstance(value, float) else high
    return value


@TRANSFORMS.register("one_hot", aliases=("dummies", "one_hot_encode"))
class OneHot(TableTransform):
    """Expand a categorical column into one indicator column per category.

    Options:
        column: the categorical column.
        categories: explicit categories (and order); others count as unknown.
        prefix: output name prefix (default ``"<column>_"``).
        max_categories: keep only the most frequent categories.
        other: name suffix of a catch-all column for unknown/rare categories.
        dtype: ``int`` (0/1, default) or ``bool``.
        drop_original: remove the source column.
        null_column: add an indicator for nulls with this name suffix.
    """

    name = "one_hot"

    def __init__(
        self,
        column: str,
        categories: Sequence[Any] | None = None,
        prefix: str | None = None,
        max_categories: int | None = None,
        other: str | None = None,
        dtype: str = "int",
        drop_original: bool = False,
        null_column: str | None = None,
    ) -> None:
        self.column = column
        self.categories = list(categories) if categories is not None else None
        self.prefix = f"{column}_" if prefix is None else prefix
        self.max_categories = check_int(max_categories, "max_categories", minimum=1, allow_none=True)
        self.other = other
        self.dtype = check_choice(dtype, ("int", "bool"), "dtype")
        self.drop_original = bool(drop_original)
        self.null_column = null_column

    def _categories(self, table: Table) -> list[Any]:
        if self.categories is not None:
            return self.categories
        counts: dict[Any, list[Any]] = {}
        for row in table.rows:
            value = row[self.column]
            if not is_null(value):
                entry = counts.setdefault(hashable(value), [value, 0])
                entry[1] += 1
        ordered = sorted(counts.values(), key=lambda e: (-e[1], str(e[0])))
        if self.max_categories is not None:
            ordered = ordered[: self.max_categories]
        return sorted((e[0] for e in ordered), key=str)

    def process(self, table: Table, ctx: Any = None) -> Table:
        table.schema.field(self.column)
        categories = self._categories(table)
        names = [f"{self.prefix}{sanitize(str(c))}" for c in categories]
        extra = [n for n in (self.other, self.null_column) if n]
        all_names = names + [f"{self.prefix}{n}" for n in extra]
        base = [f for f in table.schema if not (self.drop_original and f.name == self.column)]
        check_unique([*(f.name for f in base), *all_names], "one_hot")
        on, off = (1, 0) if self.dtype == "int" else (True, False)
        positions = {hashable(c): i for i, c in enumerate(categories)}
        rows: list[Row] = []
        for row in table.rows:
            out = {f.name: row[f.name] for f in base}
            value = row[self.column]
            hit = None if is_null(value) else positions.get(hashable(value))
            for i, name in enumerate(names):
                out[name] = on if hit == i else off
            if self.other:
                out[f"{self.prefix}{self.other}"] = on if hit is None and not is_null(value) else off
            if self.null_column:
                out[f"{self.prefix}{self.null_column}"] = on if is_null(value) else off
            rows.append(out)
        flag_type = DataType.INT if self.dtype == "int" else DataType.BOOL
        schema = Schema([*base, *(Field(n, flag_type, nullable=False) for n in all_names)])
        return Table(schema, rows, validate=False)


@TRANSFORMS.register("percent_rank", aliases=("rank_percentile", "quantile_rank"))
class PercentRank(TableTransform):
    """Percentile rank of each value within its column (or partition).

    ``method`` decides the rank of tied values: ``average`` (default),
    ``min`` or ``max``.  Ranks are scaled to ``[0, 1]`` as
    ``(rank - 1) / (n - 1)``, or multiplied by 100 with ``percent``.
    """

    name = "percent_rank"

    def __init__(
        self,
        column: str,
        output: str | None = None,
        partition_by: str | Sequence[str] | None = None,
        method: str = "average",
        descending: bool = False,
        percent: bool = False,
    ) -> None:
        self.column = column
        self.output = output or f"{column}_pct_rank"
        self.partition_by = as_list(partition_by, "partition_by")
        self.method = check_choice(method, ("average", "min", "max"), "method")
        self.descending = bool(descending)
        self.percent = bool(percent)

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.field(self.column)
        input_schema.require(self.partition_by)
        return input_schema.replace(Field(self.output, DataType.FLOAT))

    def _ranks(self, values: list[Any]) -> list[float | None]:
        present = sorted((i for i, v in enumerate(values) if not is_null(v)), key=lambda i: SortKey(values[i]))
        if self.descending:
            present.reverse()
        n = len(present)
        result: list[float | None] = [None] * len(values)
        start = 0
        while start < n:
            end = start
            while end + 1 < n and compare_values(values[present[end + 1]], values[present[start]]) == 0:
                end += 1
            rank = {"min": start, "max": end, "average": (start + end) / 2}[self.method]
            scaled = rank / (n - 1) if n > 1 else 0.0
            for position in range(start, end + 1):
                result[present[position]] = scaled * 100 if self.percent else scaled
            start = end + 1
        return result

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        groups: dict[tuple, list[int]] = {}
        for index, row in enumerate(table.rows):
            groups.setdefault(tuple(hashable(row[c]) for c in self.partition_by), []).append(index)
        ranks: list[float | None] = [None] * table.num_rows
        for indices in groups.values():
            for i, rank in zip(indices, self._ranks([table.rows[i][self.column] for i in indices])):
                ranks[i] = rank
        names = schema.names
        rows = []
        for row, rank in zip(table.rows, ranks):
            out = dict(row)
            out[self.output] = rank
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)
