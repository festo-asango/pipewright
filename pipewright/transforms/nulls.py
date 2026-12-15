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
