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
