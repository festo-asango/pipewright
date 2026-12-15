"""Statistical rules: a column aggregate or the null ratio must lie within bounds.

Aggregates are computed with :mod:`pipewright.core.aggregates`, so any
registered aggregate name works as ``stat``::

    {"type": "statistic", "column": "amount", "stat": "median", "min": 10, "max": 50}
    {"type": "mean", "column": "score", "min": 0.4, "max": 0.6}
    {"type": "stddev", "column": "latency", "max": 120}
    {"type": "null_ratio", "column": "email", "max_ratio": 0.1}
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from ..core.aggregates import make_accumulator
from ..core.errors import ConfigError, NotFoundError
from ..core.registry import AGGREGATES
from ..core.table import Table
from ..core.types import is_null
from .ratio_rules import RatioRule
from .rule import CheckResult, Rule, register_rule
from .values import as_float, check_number_option, format_value, resolve_columns

_NUMERIC_STATS = frozenset({"sum", "avg", "mean", "average", "variance", "var", "var_samp", "var_pop", "stddev",
                            "std", "stddev_samp", "stddev_pop", "median", "percentile", "quantile", "product"})


@register_rule("statistic", aliases=("stat", "aggregate"))
class StatisticRule(Rule):
    """An aggregate of a column lies within ``[min, max]`` or near ``equals``.

    ``equals`` is compared with an absolute ``tolerance`` (default 0) or a
    relative ``rel_tolerance``.  Non-numeric values are ignored for numeric
    statistics and counted in the details.  An empty column (statistic of
    ``None``) fails unless ``allow_empty`` is set.
    """

    name = "statistic"
    scope = "table"
    fixed_stat: str | None = None

    def __init__(
        self,
        column: str,
        *,
        stat: str | None = None,
        min: float | None = None,
        max: float | None = None,
        equals: float | None = None,
        tolerance: float = 0.0,
        rel_tolerance: float = 0.0,
        q: float | None = None,
        allow_empty: bool = False,
        **common: Any,
    ) -> None:
        label = stat or self.fixed_stat
        if not label:
            raise ConfigError(f"{self.name} requires 'stat' (e.g. mean, sum, stddev, median)")
        try:
            canonical = AGGREGATES.canonical_name(label)
        except NotFoundError as exc:
            raise ConfigError(f"{self.name}: {exc.message}", details={"stat": label}) from None
        self.min = check_number_option(min, "min", self.name)
        self.max = check_number_option(max, "max", self.name)
        self.equals = check_number_option(equals, "equals", self.name)
        if self.min is None and self.max is None and self.equals is None:
            raise ConfigError(f"{self.name} requires 'min', 'max' or 'equals'", details={"column": column})
        if self.equals is not None and (self.min is not None or self.max is not None):
            raise ConfigError(f"{self.name}: 'equals' cannot be combined with 'min' or 'max'")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ConfigError(f"{self.name}: min {min} is greater than max {max}")
        for option, value in (("tolerance", tolerance), ("rel_tolerance", rel_tolerance)):
            number = check_number_option(value, option, self.name)
            if number is None or number < 0:
                raise ConfigError(f"{self.name}: {option!r} must be a non-negative number")
        self._columns = resolve_columns(column, None, rule=self.name)
        self.stat = stat
        self._label = stat or (self.name if self.fixed_stat else label)
        if q is not None:
            self._label = f"{self._label}({q:g})"
        self._stat = canonical
        self.tolerance = float(tolerance)
        self.rel_tolerance = float(rel_tolerance)
        self.q = q
        self.allow_empty = bool(allow_empty)
        self._options = {"q": q} if q is not None else {}
        try:
            make_accumulator(canonical, **self._options)
        except ConfigError as exc:
            raise ConfigError(f"{self.name}: {exc.message}", details={"stat": stat}) from None
        super().__init__(**common)
