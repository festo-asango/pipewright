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
