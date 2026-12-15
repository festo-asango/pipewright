"""Referential integrity: values must exist in a reference list or table.

The reference can be a literal list of values, a :class:`Table` (or a list
of row dictionaries) together with the referenced column names, or a
zero-argument callable returning a table, which defers loading a large
dimension table until the rule first runs::

    ReferenceRule("customer_id", table=customers, reference_column="id")
    ReferenceRule(columns=["country", "region"], table=regions,
                  reference_columns=["code", "region_code"])
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from ..core.errors import ColumnNotFoundError, ConfigError
from ..core.table import Row, Table, hashable
from ..core.types import is_null
from .rule import CheckResult, RowRule, register_rule
from .values import format_value, key_has_null, resolve_columns, row_key

ReferenceSource = Table | Sequence[Mapping[str, Any]] | Callable[[], Table]


@register_rule("reference", aliases=("foreign_key", "referential_integrity", "in_reference"))
class ReferenceRule(RowRule):
    """Every (non-null) key of the checked rows exists in the reference.

    ``coverage`` optionally requires a minimum share of the reference keys to
    appear in the data, which detects truncated extracts (e.g. "every active
    store reported sales").
    """

    name = "reference"

    def __init__(
        self,
        column: str | None = None,
        *,
        columns: Sequence[str] | str | None = None,
        values: Sequence[Any] | None = None,
        table: ReferenceSource | None = None,
        reference_column: str | None = None,
        reference_columns: Sequence[str] | str | None = None,
        case_sensitive: bool = True,
        ignore_nulls: bool = True,
        coverage: float | None = None,
        **common: Any,
    ) -> None:
        self._columns = resolve_columns(column, columns, rule=self.name)
        if (values is None) == (table is None):
            raise ConfigError("reference requires exactly one of 'values' or 'table'", details={"columns": list(self._columns)})
        if values is not None and len(self._columns) != 1:
            raise ConfigError("reference: 'values' can only be used with a single column; use 'table' for composite keys")
        if values is not None and (isinstance(values, (str, bytes)) or not isinstance(values, Sequence)):
            raise ConfigError("reference: 'values' must be a list", details={"values": values})
        self._reference_columns = resolve_columns(reference_column, reference_columns, rule=self.name, required=False)
        if table is not None:
            if not self._reference_columns:
                self._reference_columns = self._columns
            if len(self._reference_columns) != len(self._columns):
                raise ConfigError(
                    f"reference: {len(self._columns)} column(s) cannot be matched against "
                    f"{len(self._reference_columns)} reference column(s)",
                )
        if coverage is not None and not (isinstance(coverage, (int, float)) and 0.0 <= coverage <= 1.0):
            raise ConfigError("reference: 'coverage' must be a number between 0 and 1", details={"coverage": coverage})
        self.values = None if values is None else list(values)
        self.table = table
        self.reference_column = reference_column
        self.reference_columns = None if reference_columns is None else list(self._reference_columns)
        self.case_sensitive = bool(case_sensitive)
        self.ignore_nulls = bool(ignore_nulls)
        self.coverage = coverage
        self._keys: set[tuple[Any, ...]] | None = None
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def _fold(self, key: tuple[Any, ...]) -> tuple[Any, ...]:
        if self.case_sensitive:
            return key
        return tuple(part.casefold() if isinstance(part, str) else part for part in key)

    def reference_keys(self) -> set[tuple[Any, ...]]:
        """Keys of the reference, loaded once and cached."""
        if self._keys is not None:
            return self._keys
        if self.values is not None:
            keys = {self._fold((hashable(v),)) for v in self.values if not is_null(v)}
        else:
            reference = self._load_table()
            for name in self._reference_columns:
                if name not in reference.schema:
                    raise ColumnNotFoundError(name, reference.columns)
            keys = set()
            for row in reference.rows:
                key = row_key(row, self._reference_columns, fold_case=not self.case_sensitive)
                if not key_has_null(key):
                    keys.add(key)
        self._keys = keys
        return keys

    def _load_table(self) -> Table:
        source = self.table
        if callable(source) and not isinstance(source, Table):
            source = source()
        if isinstance(source, Table):
            return source
        if isinstance(source, Sequence) and not isinstance(source, (str, bytes)):
            return Table.from_rows(source)
        raise ConfigError(
            f"reference: 'table' must be a Table, a list of rows or a callable returning a Table, got {type(source).__name__}",
        )

    def refresh(self) -> None:
        """Forget cached reference keys so the next check reloads them."""
        self._keys = None

    def row_passes(self, row: Row) -> bool:
        key = row_key(row, self._columns, fold_case=not self.case_sensitive)
        if key_has_null(key):
            return self.ignore_nulls
        return key in self.reference_keys()

    def describe_failure(self, failing: int, checked: int) -> str:
        return f"{failing} of {checked} rows reference {', '.join(self._columns)} values missing from the reference"

    def describe_success(self, checked: int) -> str:
        return f"all {', '.join(self._columns)} values exist in the reference"

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        keys = self.reference_keys()
        result = super().evaluate(table, indices)
        result.details["reference_keys"] = len(keys)
        if self.coverage is None or not keys:
            return result
        rows = table.rows
        seen = {row_key(rows[i], self._columns, fold_case=not self.case_sensitive) for i in indices}
        covered = len(keys & seen) / len(keys)
        result.details["coverage"] = round(covered, 6)
        if covered < self.coverage:
            unused = sorted((k for k in keys if k not in seen), key=repr)[: self.sample_size]
            note = (
                f"only {covered:.2%} of reference keys appear (expected >= {self.coverage:.2%}); "
                f"absent e.g. {', '.join(format_value(k[0] if len(k) == 1 else k) for k in unused[:3])}"
            )
            result.passed = False
            result.message = note if result.message.startswith("all ") else f"{result.message}; {note}"
            result.details["absent_keys"] = [list(k) for k in unused]
        return result
