"""Table-level rules: row counts, schema conformance, expressions and callables."""

from __future__ import annotations

import importlib
from typing import Any, Callable, Mapping, Sequence

from ..core.errors import ConfigError, ExpressionError
from ..core.schema import Schema
from ..core.table import Row, Table
from ..core.types import DataType, can_cast, common_supertype, is_null
from ..expr import CompiledExpr
from .rule import CheckResult, Rule, RowRule, bind_schema, register_rule
from .values import format_value, resolve_columns


@register_rule("row_count", aliases=("count", "rows"))
class RowCountRule(Rule):
    """The number of (selected) rows lies within bounds or equals a value."""

    name = "row_count"
    scope = "table"

    def __init__(
        self,
        *,
        min: int | None = None,
        max: int | None = None,
        equals: int | None = None,
        **common: Any,
    ) -> None:
        for option, value in (("min", min), ("max", max), ("equals", equals)):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ConfigError(f"row_count: {option!r} must be a non-negative integer, got {value!r}")
        if min is None and max is None and equals is None:
            raise ConfigError("row_count requires 'min', 'max' or 'equals'")
        if equals is not None and (min is not None or max is not None):
            raise ConfigError("row_count: 'equals' cannot be combined with 'min' or 'max'")
        if min is not None and max is not None and min > max:
            raise ConfigError(f"row_count: min {min} is greater than max {max}")
        self.min = min
        self.max = max
        self.equals = equals
        super().__init__(**common)

    def expected_text(self) -> str:
        if self.equals is not None:
            return f"exactly {self.equals}"
        if self.min is not None and self.max is not None:
            return f"between {self.min} and {self.max}"
        return f"at least {self.min}" if self.min is not None else f"at most {self.max}"

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        count = len(indices)
        if self.equals is not None:
            passed = count == self.equals
        else:
            passed = (self.min is None or count >= self.min) and (self.max is None or count <= self.max)
        scope = "matching rows" if self.where else "rows"
        message = f"{count} {scope}, expected {self.expected_text()}"
        return self.make_result(passed, message, observed=count, expected=self.expected_text(), checked_count=count)
