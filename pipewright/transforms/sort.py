"""Multi-key sorting with explicit null placement.

Sort keys can be given as:

* ``"amount"`` — ascending;
* ``"amount desc"``, ``"amount desc nulls first"``, ``"`unit price` asc nulls last"``;
* ``{"column": "amount", "descending": true, "nulls": "last"}``;
* ``{"expr": "price * qty", "descending": true}`` or a callable via ``"expr"``.

By default nulls sort first in ascending order and last in descending order,
matching :meth:`pipewright.core.table.Table.sort_by`.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any, Callable, Mapping, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Schema
from ..core.table import Row, Table
from ..core.types import SortKey, is_null
from .base import TableTransform, check_choice
from .exprs import RowExpr, resolve

_KEY_RE = re.compile(
    r"^\s*(?P<name>`[^`]+`|.+?)(?:\s+(?P<dir>asc|desc|ascending|descending))?"
    r"(?:\s+nulls\s+(?P<nulls>first|last))?\s*$",
    re.IGNORECASE,
)


@dataclasses.dataclass(frozen=True)
class SortSpec:
    """One sort key: a column (or expression), direction and null placement."""

    column: str | None
    descending: bool = False
    nulls: str = "auto"
    expr: RowExpr | None = None
    case_sensitive: bool = True

    @property
    def nulls_first(self) -> bool:
        if self.nulls == "auto":
            return not self.descending
        return self.nulls == "first"

    def label(self) -> str:
        target = self.column if self.column is not None else (self.expr.describe() if self.expr else "?")
        return f"{target} {'desc' if self.descending else 'asc'} nulls {'first' if self.nulls_first else 'last'}"

    def bind(self, schema: Schema) -> "SortSpec":
        if self.expr is not None:
            return dataclasses.replace(self, expr=self.expr.bind(schema))
        assert self.column is not None
        schema.field(self.column)  # raises ColumnNotFoundError
        return self

    def value_getter(self) -> Callable[[Row], Any]:
        if self.expr is not None:
            expr = self.expr
            getter: Callable[[Row], Any] = expr.evaluate
        else:
            column = self.column
            assert column is not None
            getter = lambda row: row[column]  # noqa: E731
        if self.case_sensitive:
            return getter
        return lambda row: _fold(getter(row))
