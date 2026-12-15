"""Core column rules: nulls, uniqueness, ranges, value sets and ordering."""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from ..core.errors import ConfigError, TypeCoercionError
from ..core.table import Row, Table, hashable
from ..core.types import DataType, coerce, compare_values, is_null
from .rule import CheckResult, Rule, RowRule, register_rule
from .values import display_key, format_value, is_blank, key_has_null, resolve_columns, row_key

_INCLUSIVE = {
    True: (True, True),
    False: (False, False),
    "both": (True, True),
    "neither": (False, False),
    "min": (True, False),
    "left": (True, False),
    "max": (False, True),
    "right": (False, True),
}


@register_rule("not_null", aliases=("required", "not_empty"))
class NotNullRule(RowRule):
    """Every selected row has a value in each of the given columns.

    With ``blank_is_null`` strings consisting only of whitespace count as
    missing too, which catches empty CSV cells read as ``""``.
    """

    name = "not_null"

    def __init__(
        self,
        column: str | None = None,
        *,
        columns: Sequence[str] | str | None = None,
        blank_is_null: bool = False,
        **common: Any,
    ) -> None:
        self._columns = resolve_columns(column, columns, rule=self.name)
        self.blank_is_null = bool(blank_is_null)
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def _missing(self, value: Any) -> bool:
        return is_blank(value) if self.blank_is_null else is_null(value)

    def row_passes(self, row: Row) -> bool:
        return not any(self._missing(row[name]) for name in self._columns)

    def offending_value(self, row: Row) -> Any:
        if len(self._columns) == 1:
            return row[self._columns[0]]
        return [name for name in self._columns if self._missing(row[name])]

    def examples_in_message(self) -> bool:
        return len(self._columns) > 1

    def describe_failure(self, failing: int, checked: int) -> str:
        what = "blank or null" if self.blank_is_null else "null"
        return f"{failing} of {checked} rows have {what} values in {', '.join(self._columns)}"

    def describe_success(self, checked: int) -> str:
        return f"no nulls in {', '.join(self._columns)} ({checked} rows)"
