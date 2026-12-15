"""Duplicate removal."""

from __future__ import annotations

from typing import Any, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType
from .base import TableTransform, check_choice, incr_metric
from .columns import SelectorSpec, select_columns
from .sort import parse_sort_keys, sort_key_function, sort_rows


class _KeyBuilder:
    """Builds hashable duplicate-detection keys with optional normalisation."""

    def __init__(self, columns: Sequence[str], ignore_case: bool, trim: bool) -> None:
        self.columns = list(columns)
        self.ignore_case = ignore_case
        self.trim = trim

    def __call__(self, row: Row) -> tuple:
        return tuple(self._normalise(row[c]) for c in self.columns)

    def _normalise(self, value: Any) -> Any:
        if isinstance(value, str):
            if self.trim:
                value = value.strip()
            if self.ignore_case:
                value = value.casefold()
            return value
        return hashable(value)
