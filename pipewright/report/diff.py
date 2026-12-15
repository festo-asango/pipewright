"""Row-level comparison of two versions of a table.

:func:`table_diff` matches rows by key columns and reports rows that were
added, removed or changed, with the old and new value of every changed
column, plus schema differences.  :meth:`TableDiff.to_report` turns the
result into a report.
"""

from __future__ import annotations

import dataclasses
import decimal
from typing import Any, Sequence

from ..core.errors import ConfigError, SchemaError
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, is_null
from .chartspec import bar_chart
from .colfmt import format_value
from .document import Report
from .inline import code


@dataclasses.dataclass(frozen=True)
class ColumnChange:
    """One column whose value differs between the old and new row."""

    column: str
    old: Any
    new: Any


@dataclasses.dataclass
class RowChange:
    """A key present in both tables whose compared columns differ."""

    key: tuple[Any, ...]
    changes: list[ColumnChange]
    old: Row
    new: Row


@dataclasses.dataclass
class TableDiff:
    """Result of :func:`table_diff`."""

    key: list[str]
    added: Table
    removed: Table
    changed: list[RowChange]
    unchanged: int
    columns_added: list[str] = dataclasses.field(default_factory=list)
    columns_removed: list[str] = dataclasses.field(default_factory=list)
    columns_retyped: list[tuple[str, DataType, DataType]] = dataclasses.field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.removed or self.changed or self.columns_added or self.columns_removed or self.columns_retyped)

    def column_change_counts(self) -> dict[str, int]:
        """Number of changed rows per column, most changed first."""
        counts: dict[str, int] = {}
        for row in self.changed:
            for change in row.changes:
                counts[change.column] = counts.get(change.column, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))

    def summary(self) -> dict[str, Any]:
        return {
            "added": self.added.num_rows,
            "removed": self.removed.num_rows,
            "changed": len(self.changed),
            "unchanged": self.unchanged,
            "column_changes": self.column_change_counts(),
        }

    def changes_table(self) -> Table:
        """Long-format table: one row per changed cell (key columns, column, old, new)."""
        rows = []
        for row in self.changed:
            base = dict(zip(self.key, row.key))
            for change in row.changes:
                rows.append({**base, "column": change.column, "old": format_value(change.old), "new": format_value(change.new)})
        fields = [Field(n, DataType.ANY) for n in self.key]
        fields += [Field("column", DataType.STRING), Field("old", DataType.STRING), Field("new", DataType.STRING)]
        return Table(Schema(fields), rows)

    def to_report(self, title: str = "Table diff", *, max_rows: int = 20) -> Report:
        """Counts, schema changes and samples of added, removed and changed rows."""
        report = Report(title, metadata={"key": ", ".join(self.key)})
        report.key_values(
            [
                ("Added rows", self.added.num_rows),
                ("Removed rows", self.removed.num_rows),
                ("Changed rows", len(self.changed)),
                ("Unchanged rows", self.unchanged),
            ]
        )
        if not self.has_changes:
            report.callout("The tables are identical on the compared columns.", "success")
            return report
        schema_notes = [f"Added column {code(n)}" for n in self.columns_added]
        schema_notes += [f"Removed column {code(n)}" for n in self.columns_removed]
        schema_notes += [f"{code(n)} changed type from {old.value} to {new.value}" for n, old, new in self.columns_retyped]
        if schema_notes:
            report.warning("The schema changed.", title="Schema changes")
            report.bullets(schema_notes)
        counts = self.column_change_counts()
        if self.changed:
            with report.section("Changed rows") as section:
                if len(counts) > 1:
                    section.chart(bar_chart(list(counts), list(counts.values()), horizontal=True, title="Changed rows per column"))
                section.table(self.changes_table(), max_rows=max_rows)
        if self.added:
            report.section("Added rows").table(self.added, max_rows=max_rows)
        if self.removed:
            report.section("Removed rows").table(self.removed, max_rows=max_rows)
        return report


def _equal(a: Any, b: Any, tolerance: float) -> bool:
    if is_null(a) or is_null(b):
        return is_null(a) and is_null(b)
    numeric = all(isinstance(v, (int, float, decimal.Decimal)) and not isinstance(v, bool) for v in (a, b))
    if numeric and tolerance:
        return abs(float(a) - float(b)) <= tolerance
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return bool(a == b)


def _index(table: Table, key: list[str], label: str) -> dict[tuple[Any, ...], Row]:
    index: dict[tuple[Any, ...], Row] = {}
    for row in table:
        values = tuple(row[k] for k in key)
        if any(is_null(v) for v in values):
            raise SchemaError(f"{label} table has a null key", details={"key": key, "row": {k: row[k] for k in key}})
        lookup = tuple(hashable(v) for v in values)
        if lookup in index:
            raise SchemaError(f"{label} table has duplicate key {values!r}", details={"key": key})
        index[lookup] = row
    return index


def table_diff(
    old: Table,
    new: Table,
    key: str | Sequence[str],
    *,
    columns: Sequence[str] | None = None,
    tolerance: float = 0.0,
) -> TableDiff:
    """Compare ``old`` and ``new`` row by row, matching rows on ``key``.

    Compared columns default to every non-key column present in both
    tables; ``columns`` restricts the comparison.  Numeric values within
    ``tolerance`` count as equal.  Null and duplicate keys raise
    :class:`~pipewright.core.errors.SchemaError`.
    """
    keys = [key] if isinstance(key, str) else list(key)
    if not keys:
        raise ConfigError("table_diff needs at least one key column")
    if tolerance < 0:
        raise ConfigError("tolerance must not be negative", details={"tolerance": tolerance})
    old.schema.require(keys)
    new.schema.require(keys)
    shared = [c for c in old.columns if c in new.schema and c not in keys]
    if columns is not None:
        old.schema.require(columns)
        new.schema.require(columns)
        shared = [c for c in columns if c not in keys]
    old_index = _index(old, keys, "old")
    new_index = _index(new, keys, "new")
    added = [row for lookup, row in new_index.items() if lookup not in old_index]
    removed = [row for lookup, row in old_index.items() if lookup not in new_index]
    changed: list[RowChange] = []
    unchanged = 0
    for lookup, new_row in new_index.items():
        old_row = old_index.get(lookup)
        if old_row is None:
            continue
        diffs = [ColumnChange(c, old_row[c], new_row[c]) for c in shared if not _equal(old_row[c], new_row[c], tolerance)]
        if diffs:
            changed.append(RowChange(tuple(new_row[k] for k in keys), diffs, old_row, new_row))
        else:
            unchanged += 1
    retyped = [
        (f.name, f.dtype, new.schema.dtype_of(f.name))
        for f in old.schema
        if f.name in new.schema and new.schema.dtype_of(f.name) != f.dtype
    ]
    return TableDiff(
        key=keys,
        added=Table(new.schema, added, validate=False),
        removed=Table(old.schema, removed, validate=False),
        changed=changed,
        unchanged=unchanged,
        columns_added=[c for c in new.columns if c not in old.schema],
        columns_removed=[c for c in old.columns if c not in new.schema],
        columns_retyped=retyped,
    )
