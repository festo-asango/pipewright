"""Aggregate column rules comparing a ratio with a threshold.

Unlike row rules, these judge a column as a whole: a column that is 98%
complete passes a ``min_ratio`` of 0.95 even though individual rows are
null.  They therefore never mark rows as invalid in ``filter`` mode.
"""

from __future__ import annotations

from typing import Any, Sequence

from ..core.errors import ConfigError
from ..core.table import Table
from ..core.types import is_null
from .rule import CheckResult, Rule, register_rule
from .values import check_ratio_option, is_blank, key_has_null, ratio, resolve_columns, row_key


class RatioRule(Rule):
    """Shared threshold handling for rules measuring a ratio in ``[0, 1]``."""

    metric: str = "ratio"

    def __init__(self, *, min_ratio: float | None = None, max_ratio: float | None = None, **common: Any) -> None:
        self.min_ratio = check_ratio_option(min_ratio, "min_ratio", self.name)
        self.max_ratio = check_ratio_option(max_ratio, "max_ratio", self.name)
        if self.min_ratio is None and self.max_ratio is None:
            raise ConfigError(f"{self.name} requires 'min_ratio' or 'max_ratio'")
        if self.min_ratio is not None and self.max_ratio is not None and self.min_ratio > self.max_ratio:
            raise ConfigError(f"{self.name}: min_ratio {self.min_ratio} is greater than max_ratio {self.max_ratio}")
        super().__init__(**common)

    def expected_text(self) -> str:
        if self.min_ratio is not None and self.max_ratio is not None:
            return f"between {self.min_ratio:.2%} and {self.max_ratio:.2%}"
        if self.min_ratio is not None:
            return f">= {self.min_ratio:.2%}"
        return f"<= {self.max_ratio:.2%}"

    def within(self, observed: float) -> bool:
        if self.min_ratio is not None and observed < self.min_ratio:
            return False
        return self.max_ratio is None or observed <= self.max_ratio

    def verdict(self, observed: float, checked: int, *, failing_count: int = 0, details: dict[str, Any] | None = None) -> CheckResult:
        label = ", ".join(self.columns)
        passed = self.within(observed)
        message = f"{self.metric} of {label} is {observed:.2%} (expected {self.expected_text()})"
        return self.make_result(
            passed, message, observed=round(observed, 6), expected=self.expected_text(),
            failing_count=0 if passed else failing_count, checked_count=checked, details=details,
        )


@register_rule("completeness", aliases=("not_null_ratio", "fill_rate"))
class CompletenessRule(RatioRule):
    """Share of non-null values in a column is at least ``min_ratio``.

    For several columns a row counts as complete only if all of them are set.
    """

    name = "completeness"
    metric = "completeness"

    def __init__(
        self,
        column: str | None = None,
        *,
        columns: Sequence[str] | str | None = None,
        min_ratio: float = 1.0,
        blank_is_null: bool = False,
        **common: Any,
    ) -> None:
        self._columns = resolve_columns(column, columns, rule=self.name)
        self.blank_is_null = bool(blank_is_null)
        super().__init__(min_ratio=min_ratio, **common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        missing = is_blank if self.blank_is_null else is_null
        rows = table.rows
        incomplete = sum(1 for i in indices if any(missing(rows[i][name]) for name in self._columns))
        checked = len(indices)
        observed = ratio(checked - incomplete, checked)
        return self.verdict(observed, checked, failing_count=incomplete, details={"missing": incomplete})


@register_rule("uniqueness_ratio", aliases=("distinct_ratio", "cardinality_ratio"))
class UniquenessRatioRule(RatioRule):
    """Share of distinct keys among the checked values lies within bounds.

    ``basis`` chooses the denominator: ``"non_null"`` (default) counts only
    keys without nulls, ``"rows"`` all checked rows.  A low ``max_ratio`` is
    a handy guard that a categorical column did not explode into free text.
    """

    name = "uniqueness_ratio"
    metric = "uniqueness"

    def __init__(
        self,
        column: str | None = None,
        *,
        columns: Sequence[str] | str | None = None,
        min_ratio: float | None = None,
        max_ratio: float | None = None,
        basis: str = "non_null",
        case_sensitive: bool = True,
        **common: Any,
    ) -> None:
        if basis not in ("non_null", "rows"):
            raise ConfigError(f"uniqueness_ratio: basis must be 'non_null' or 'rows', got {basis!r}")
        self._columns = resolve_columns(column, columns, rule=self.name)
        self.basis = basis
        self.case_sensitive = bool(case_sensitive)
        super().__init__(min_ratio=min_ratio, max_ratio=max_ratio, **common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        rows = table.rows
        distinct: set[tuple[Any, ...]] = set()
        counted = 0
        for index in indices:
            key = row_key(rows[index], self._columns, fold_case=not self.case_sensitive)
            if key_has_null(key):
                if self.basis == "rows":
                    counted += 1
                continue
            counted += 1
            distinct.add(key)
        observed = ratio(len(distinct), counted)
        return self.verdict(
            observed, len(indices), failing_count=counted - len(distinct),
            details={"distinct": len(distinct), "counted": counted},
        )
