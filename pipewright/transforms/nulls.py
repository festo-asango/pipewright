"""Null handling: filling and dropping missing values."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.aggregates import make_accumulator
from ..core.errors import TransformError, TypeCoercionError
from ..core.registry import TRANSFORMS
from ..core.schema import Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, coerce, is_null, type_of
from .base import TableTransform, as_list, check_choice, check_int, incr_metric
from .columns import SelectorSpec, select_columns

#: Strategies computing one statistic per column.
_STATISTICS = {"mean": "mean", "median": "median", "mode": "mode", "min": "min", "max": "max"}
_STRATEGIES = ("constant", "forward", "backward", *_STATISTICS)
_STRATEGY_ALIASES = {"ffill": "forward", "pad": "forward", "bfill": "backward", "average": "mean", "avg": "mean"}


@TRANSFORMS.register("fill_null", aliases=("fillna", "fill_nulls"))
class FillNull(TableTransform):
    """Replace nulls with constants, neighbouring values or column statistics.

    Options:
        values: per-column constants, e.g. ``{"qty": 0, "region": "unknown"}``.
        value: one constant for every column selected by ``columns``.
        strategy: ``constant`` (default), ``forward``/``ffill``,
            ``backward``/``bfill``, ``mean``, ``median``, ``mode``, ``min`` or
            ``max``; applied to ``columns``.
        columns: selection spec for ``value``/``strategy`` (default: every
            column; numeric columns for mean/median; columns whose type
            matches ``value`` for constants).
        limit: maximum number of consecutive nulls filled by forward/backward.
        partition_by: fill forward/backward and compute statistics within
            groups of these columns.
        treat_empty_as_null: also fill empty (or whitespace-only) strings.
    """

    name = "fill_null"

    def __init__(
        self,
        values: Mapping[str, Any] | None = None,
        value: Any = None,
        strategy: str = "constant",
        columns: SelectorSpec = None,
        limit: int | None = None,
        partition_by: str | Sequence[str] | None = None,
        treat_empty_as_null: bool = False,
    ) -> None:
        self.values = dict(values or {})
        self.value = value
        normalised = _STRATEGY_ALIASES.get(str(strategy).lower(), str(strategy).lower())
        self.strategy = check_choice(normalised, _STRATEGIES, "strategy")
        self.columns = columns
        self.limit = check_int(limit, "limit", minimum=1, allow_none=True)
        self.partition_by = as_list(partition_by, "partition_by")
        self.treat_empty_as_null = bool(treat_empty_as_null)
        if self.strategy == "constant" and value is None and not self.values:
            raise TransformError("fill_null needs 'values', 'value' or a non-constant 'strategy'")
        if self.limit is not None and self.strategy not in ("forward", "backward"):
            raise TransformError("fill_null 'limit' only applies to forward/backward strategies")

    def _is_missing(self, value: Any) -> bool:
        if is_null(value):
            return True
        return self.treat_empty_as_null and isinstance(value, str) and not value.strip()

    def _strategy_columns(self, schema: Schema) -> list[str]:
        if self.strategy == "constant" and self.value is None:
            return []
        if self.columns is not None:
            names = select_columns(schema, self.columns, allow_empty=False)
        elif self.strategy in ("mean", "median"):
            names = [f.name for f in schema if f.dtype.is_numeric]
        elif self.strategy == "constant":
            # Without explicit columns a constant only fills columns of a matching kind,
            # so ``value=0`` does not turn null strings into "0".
            kind = type_of(self.value)
            names = [
                f.name
                for f in schema
                if f.dtype in (kind, DataType.ANY)
                or (f.dtype.is_numeric and kind in (DataType.INT, DataType.FLOAT))
            ]
        else:
            names = list(schema.names)
        return [n for n in names if n not in self.values and n not in self.partition_by]

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = table.schema
        schema.require(self.values)
        schema.require(self.partition_by)
        rows = table.to_dicts()
        filled = 0
        for name, constant in self.values.items():
            filled += self._fill_constant(rows, name, _typed(constant, schema.field(name).dtype, name))
        targets = self._strategy_columns(schema)
        if targets:
            groups = _partition(rows, self.partition_by)
            for name in targets:
                if self.strategy == "constant":
                    filled += self._fill_constant(rows, name, _typed(self.value, schema.field(name).dtype, name))
                    continue
                for members in groups:
                    if self.strategy == "forward":
                        filled += self._fill_directional(members, name)
                    elif self.strategy == "backward":
                        filled += self._fill_directional(list(reversed(members)), name)
                    else:
                        filled += self._fill_statistic(members, name, schema.field(name).dtype)
        incr_metric(ctx, f"transform.{self.label}.values_filled", filled)
        return Table(schema, rows, validate=False)

    def _fill_constant(self, rows: list[Row], name: str, constant: Any) -> int:
        count = 0
        for row in rows:
            if self._is_missing(row[name]):
                row[name] = constant
                count += 1
        return count

    def _fill_directional(self, rows: Sequence[Row], name: str) -> int:
        count = 0
        last: Any = None
        have_last = False
        run = 0
        for row in rows:
            if self._is_missing(row[name]):
                run += 1
                if have_last and (self.limit is None or run <= self.limit):
                    row[name] = last
                    count += 1
            else:
                last, have_last, run = row[name], True, 0
        return count

    def _fill_statistic(self, rows: Sequence[Row], name: str, dtype: DataType) -> int:
        accumulator = make_accumulator(_STATISTICS[self.strategy])
        for row in rows:
            if not self._is_missing(row[name]):
                accumulator.add(row[name])
        statistic = accumulator.result()
        if statistic is None:
            return 0
        if dtype is DataType.INT and isinstance(statistic, float):
            statistic = round(statistic)
        return self._fill_constant(list(rows), name, statistic)

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.require(self.values)
        return input_schema


def _typed(value: Any, dtype: DataType, column: str) -> Any:
    """Coerce a fill constant to the column type so the schema stays valid."""
    try:
        return coerce(value, dtype)
    except TypeCoercionError as exc:
        raise TransformError(
            f"fill value {value!r} does not fit column {column!r} of type {dtype.value}",
            details={"column": column, "value": value},
        ) from exc


def _partition(rows: list[Row], keys: list[str]) -> list[list[Row]]:
    if not keys:
        return [rows]
    groups: dict[tuple, list[Row]] = {}
    for row in rows:
        groups.setdefault(tuple(hashable(row[k]) for k in keys), []).append(row)
    return list(groups.values())


@TRANSFORMS.register("drop_nulls", aliases=("dropna",))
class DropNulls(TableTransform):
    """Remove rows with missing values.

    Options:
        columns: selection spec of the columns to inspect (default: all).
        how: ``"any"`` (default) drops rows with a null in any inspected
            column; ``"all"`` only drops rows where every inspected column is null.
        min_non_null: keep rows with at least this many non-null inspected
            values (overrides ``how``).
    """

    name = "drop_nulls"

    def __init__(self, columns: SelectorSpec = None, how: str = "any", min_non_null: int | None = None) -> None:
        self.columns = columns
        self.how = check_choice(how, ("any", "all"), "how")
        self.min_non_null = check_int(min_non_null, "min_non_null", minimum=0, allow_none=True)

    def process(self, table: Table, ctx: Any = None) -> Table:
        names = select_columns(table.schema, self.columns, default_all=True)
        if not names:
            return table
        if self.min_non_null is not None:
            threshold = self.min_non_null
        else:
            threshold = len(names) if self.how == "any" else 1
        kept = [row for row in table.rows if sum(not is_null(row[n]) for n in names) >= threshold]
        incr_metric(ctx, f"transform.{self.label}.rows_removed", table.num_rows - len(kept))
        return Table(table.schema, kept, validate=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        return input_schema
