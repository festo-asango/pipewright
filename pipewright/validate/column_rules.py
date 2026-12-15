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


@register_rule("range", aliases=("between", "value_range"))
class RangeRule(RowRule):
    """Values lie between ``min`` and ``max``.

    ``inclusive`` is ``True`` (both bounds included, the default), ``False``,
    or one of ``"both"``, ``"neither"``, ``"min"`` and ``"max"`` naming the
    included bound.  Bounds given as strings are converted to the column's
    type, so ``{"min": "2024-01-01"}`` works for a date column.  Nulls pass;
    combine with ``not_null`` to forbid them.
    """

    name = "range"

    def __init__(
        self,
        column: str,
        *,
        min: Any = None,
        max: Any = None,
        inclusive: bool | str = True,
        **common: Any,
    ) -> None:
        if min is None and max is None:
            raise ConfigError("range requires 'min', 'max' or both", details={"column": column})
        if inclusive not in _INCLUSIVE:
            raise ConfigError(
                f"range: inclusive must be a boolean or one of both/neither/min/max, got {inclusive!r}",
                details={"inclusive": inclusive},
            )
        if min is not None and max is not None and compare_values(min, max) > 0:
            raise ConfigError(f"range: min {min!r} is greater than max {max!r}", details={"column": column})
        self._columns = resolve_columns(column, None, rule=self.name)
        self.min = min
        self.max = max
        self.inclusive = inclusive
        self._low_inclusive, self._high_inclusive = _INCLUSIVE[inclusive]
        self._low = min
        self._high = max
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def prepare(self, table: Table) -> None:
        dtype = table.schema.dtype_of(self._columns[0])
        self._low = _bound_for(self.min, dtype, "min")
        self._high = _bound_for(self.max, dtype, "max")

    def row_passes(self, row: Row) -> bool:
        value = row[self._columns[0]]
        if is_null(value):
            return True
        try:
            if self._low is not None:
                if value < self._low or (not self._low_inclusive and value == self._low):
                    return False
            if self._high is not None:
                if value > self._high or (not self._high_inclusive and value == self._high):
                    return False
        except TypeError:
            return False
        return True

    def expected_text(self) -> str:
        low = "-inf" if self.min is None else format_value(self.min)
        high = "+inf" if self.max is None else format_value(self.max)
        left = "[" if self._low_inclusive and self.min is not None else "("
        right = "]" if self._high_inclusive and self.max is not None else ")"
        return f"{left}{low}, {high}{right}"

    def describe_failure(self, failing: int, checked: int) -> str:
        return f"{failing} of {checked} values of {self._columns[0]} fall outside {self.expected_text()}"

    def describe_success(self, checked: int) -> str:
        return f"all values of {self._columns[0]} within {self.expected_text()}"

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        result = super().evaluate(table, indices)
        result.expected = self.expected_text()
        return result


@register_rule("allowed_values", aliases=("in_set", "accepted_values", "enum"))
class AllowedValuesRule(RowRule):
    """Values belong to a fixed set.

    String comparison can be made case-insensitive and whitespace tolerant.
    Nulls pass unless ``allow_null`` is false.
    """

    name = "allowed_values"
    _negate = False

    def __init__(
        self,
        column: str,
        *,
        values: Iterable[Any],
        case_sensitive: bool = True,
        strip: bool = False,
        allow_null: bool = True,
        **common: Any,
    ) -> None:
        if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
            raise ConfigError(f"{self.name}: 'values' must be a list of values", details={"values": values})
        self._columns = resolve_columns(column, None, rule=self.name)
        self.values = list(values)
        if not self.values and not self._negate:
            raise ConfigError(f"{self.name}: 'values' must not be empty", details={"column": column})
        self.case_sensitive = bool(case_sensitive)
        self.strip = bool(strip)
        self.allow_null = bool(allow_null)
        self._lookup = {self._normalise(v) for v in self.values if not is_null(v)}
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def _normalise(self, value: Any) -> Any:
        if isinstance(value, str):
            if self.strip:
                value = value.strip()
            if not self.case_sensitive:
                value = value.casefold()
        return hashable(value)

    def row_passes(self, row: Row) -> bool:
        value = row[self._columns[0]]
        if is_null(value):
            return self.allow_null
        try:
            member = self._normalise(value) in self._lookup
        except TypeError:
            member = False
        return member != self._negate

    def describe_failure(self, failing: int, checked: int) -> str:
        shown = ", ".join(format_value(v) for v in self.values[:8])
        if len(self.values) > 8:
            shown += ", ..."
        return f"{failing} of {checked} values of {self._columns[0]} are not in {{{shown}}}"

    def describe_success(self, checked: int) -> str:
        return f"all values of {self._columns[0]} are allowed"
