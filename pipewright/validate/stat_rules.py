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

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    @property
    def rule_id(self) -> str:
        if self.id:
            return self.id
        if self.fixed_stat and self.stat is None:
            return f"{self.name}:{self._columns[0]}"
        return f"{self.name}:{self._label}:{self._columns[0]}"

    def compute(self, table: Table, indices: Sequence[int]) -> tuple[Any, int]:
        """The statistic over the selected rows and the number of ignored non-numeric values."""
        accumulator = make_accumulator(self._stat, **self._options)
        numeric = self._stat in _NUMERIC_STATS
        ignored = 0
        name = self._columns[0]
        rows = table.rows
        for index in indices:
            value = rows[index][name]
            if numeric and not is_null(value):
                number = as_float(value)
                if number is None:
                    ignored += 1
                    continue
                value = number
            accumulator.add(value)
        return accumulator.result(), ignored

    def expected_text(self) -> str:
        if self.equals is not None:
            slack = []
            if self.tolerance:
                slack.append(f"±{self.tolerance:g}")
            if self.rel_tolerance:
                slack.append(f"±{self.rel_tolerance:.1%}")
            return f"= {self.equals:g}" + (f" ({', '.join(slack)})" if slack else "")
        if self.min is not None and self.max is not None:
            return f"between {self.min:g} and {self.max:g}"
        return f">= {self.min:g}" if self.min is not None else f"<= {self.max:g}"

    def within(self, observed: float) -> bool:
        if self.equals is not None:
            allowed = max(self.tolerance, abs(self.equals) * self.rel_tolerance)
            return abs(observed - self.equals) <= allowed
        if self.min is not None and observed < self.min:
            return False
        return self.max is None or observed <= self.max

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        value, ignored = self.compute(table, indices)
        label = f"{self._label} of {self._columns[0]}"
        details = {"ignored_values": ignored} if ignored else {}
        expected = self.expected_text()
        if value is None:
            passed = self.allow_empty
            return self.make_result(passed, f"{label} is undefined (no values)", expected=expected,
                                    checked_count=len(indices), details=details)
        observed = as_float(value)
        if observed is None or math.isnan(observed):
            return self.make_result(False, f"{label} is not numeric: {format_value(value)}", observed=value,
                                    expected=expected, checked_count=len(indices), details=details)
        passed = self.within(observed)
        message = f"{label} is {observed:.6g} (expected {expected})"
        return self.make_result(passed, message, observed=observed, expected=expected,
                                checked_count=len(indices), failing_count=0 if passed else 1, details=details)


@register_rule("mean", aliases=("mean_between", "avg"))
class MeanRule(StatisticRule):
    """The mean of a column lies within bounds."""

    name = "mean"
    fixed_stat = "avg"


@register_rule("sum", aliases=("sum_between", "total"))
class SumRule(StatisticRule):
    """The sum of a column lies within bounds."""

    name = "sum"
    fixed_stat = "sum"


@register_rule("stddev", aliases=("stddev_between", "std"))
class StdDevRule(StatisticRule):
    """The sample standard deviation of a column lies within bounds."""

    name = "stddev"
    fixed_stat = "stddev"


@register_rule("null_ratio", aliases=("max_null_ratio", "null_rate"))
class NullRatioRule(RatioRule):
    """The share of null values in a column stays below ``max_ratio`` (and above ``min_ratio``)."""

    name = "null_ratio"
    metric = "null ratio"

    def __init__(
        self,
        column: str,
        *,
        max_ratio: float | None = None,
        min_ratio: float | None = None,
        **common: Any,
    ) -> None:
        self._columns = resolve_columns(column, None, rule=self.name)
        super().__init__(min_ratio=min_ratio, max_ratio=max_ratio, **common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        name = self._columns[0]
        rows = table.rows
        nulls = sum(1 for i in indices if is_null(rows[i][name]))
        checked = len(indices)
        observed = nulls / checked if checked else 0.0
        return self.verdict(observed, checked, failing_count=nulls, details={"nulls": nulls})
