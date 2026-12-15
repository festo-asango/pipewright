"""Value lookups through a dictionary or a reference table."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, infer_type, is_null
from .base import MultiTableTransform, TableTransform, as_list, check_choice, incr_metric

_ON_MISSING = ("default", "keep", "null", "error")


class _LookupCore:
    """Shared lookup logic for the dictionary and table variants."""

    def __init__(
        self,
        column: str,
        default: Any,
        on_missing: str,
        ignore_case: bool,
    ) -> None:
        if not isinstance(column, str) or not column:
            raise TransformError("lookup needs the name of the 'column' to look up")
        self.column = column
        self.default = default
        self.on_missing = check_choice(on_missing, _ON_MISSING, "on_missing")
        self.ignore_case = bool(ignore_case)

    def normalise_key(self, value: Any) -> Any:
        if self.ignore_case and isinstance(value, str):
            return value.casefold()
        return hashable(value)

    def apply_mapping(
        self,
        table: Table,
        mapping: Mapping[Any, tuple],
        outputs: Sequence[str],
        types: Sequence[DataType],
        ctx: Any,
        label: str,
    ) -> Table:
        """Look up every row's key in ``mapping`` (key -> tuple of output values)."""
        table.schema.field(self.column)
        missing = 0
        rows: list[Row] = []
        for index, row in enumerate(table.rows):
            key_value = row[self.column]
            found = None if is_null(key_value) else mapping.get(self.normalise_key(key_value))
            if found is None:
                if not is_null(key_value):
                    missing += 1
                found = self._missing(row, key_value, index, outputs)
            new_row = dict(row)
            new_row.update(zip(outputs, found))
            rows.append(new_row)
        incr_metric(ctx, f"transform.{label}.misses", missing)
        schema = table.schema
        for name, dtype in zip(outputs, types):
            existing = schema.get(name)
            if existing is not None and self.on_missing == "keep" and existing.dtype is not dtype:
                # Unmatched rows keep values of the old type.
                dtype = DataType.ANY
            field = existing.with_type(dtype).with_nullable(True) if existing else Field(name, dtype)
            schema = schema.replace(field)
        order = schema.names
        return Table(schema, [{n: r[n] for n in order} for r in rows], validate=False)

    def _missing(self, row: Row, key_value: Any, index: int, outputs: Sequence[str]) -> tuple:
        if self.on_missing == "error" and not is_null(key_value):
            raise TransformError(
                f"lookup found no entry for {key_value!r} (column {self.column!r}, row {index})",
                details={"column": self.column, "value": key_value, "row": index},
            )
        if self.on_missing == "keep":
            return tuple(row.get(name) for name in outputs)
        if self.on_missing == "null":
            return (None,) * len(outputs)
        if isinstance(self.default, Mapping) and len(outputs) > 1:
            return tuple(self.default.get(name) for name in outputs)
        return (self.default,) * len(outputs)
