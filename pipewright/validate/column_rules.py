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


@register_rule("unique", aliases=("unique_key", "primary_key"))
class UniqueRule(Rule):
    """No two selected rows share the same values in the given columns.

    ``ignore_nulls`` (the default) follows SQL semantics: keys containing a
    null never collide.  ``flag`` chooses which rows are reported: ``"all"``
    marks every row of a duplicated key, ``"duplicates"`` keeps the first
    occurrence and marks only the later ones, which makes the rule usable for
    deduplicating in ``filter`` mode.
    """

    name = "unique"
    row_level = True

    def __init__(
        self,
        column: str | None = None,
        *,
        columns: Sequence[str] | str | None = None,
        ignore_nulls: bool = True,
        case_sensitive: bool = True,
        flag: str = "all",
        **common: Any,
    ) -> None:
        self._columns = resolve_columns(column, columns, rule=self.name)
        if flag not in ("all", "duplicates"):
            raise ConfigError(f"unique: flag must be 'all' or 'duplicates', got {flag!r}", details={"flag": flag})
        self.ignore_nulls = bool(ignore_nulls)
        self.case_sensitive = bool(case_sensitive)
        self.flag = flag
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        rows = table.rows
        groups: dict[tuple[Any, ...], list[int]] = {}
        for index in indices:
            key = row_key(rows[index], self._columns, fold_case=not self.case_sensitive)
            if self.ignore_nulls and key_has_null(key):
                continue
            groups.setdefault(key, []).append(index)
        duplicated = [members for members in groups.values() if len(members) > 1]
        checked = len(indices)
        label = ", ".join(self._columns)
        if not duplicated:
            return self.make_result(
                True, f"{label} is unique across {checked} rows", observed=0, checked_count=checked,
                details={"distinct_keys": len(groups)},
            )
        failing: list[int] = []
        for members in duplicated:
            failing.extend(members if self.flag == "all" else members[1:])
        failing.sort()
        samples = [display_key(rows[members[0]], self._columns) for members in duplicated]
        worst = max(duplicated, key=len)
        message = (
            f"{len(duplicated)} duplicated key(s) in {label} affecting {sum(len(m) for m in duplicated)} rows; "
            f"e.g. {', '.join(format_value(v) for v in samples[:3])}"
        )
        return self.make_result(
            False, message, failing_indices=failing, failing_values=samples,
            observed=len(duplicated), checked_count=checked,
            details={
                "duplicate_keys": len(duplicated),
                "distinct_keys": len(groups),
                "max_occurrences": len(worst),
            },
        )
