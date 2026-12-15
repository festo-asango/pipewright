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


def _fold(value: Any) -> Any:
    return value.casefold() if isinstance(value, str) else value


def parse_sort_key(spec: Any, *, descending: bool = False, nulls: str = "auto", case_sensitive: bool = True) -> SortSpec:
    """Parse one sort key in any supported form."""
    if isinstance(spec, SortSpec):
        return spec
    if isinstance(spec, str):
        match = _KEY_RE.match(spec)
        if not match:
            raise TransformError(f"invalid sort key {spec!r}", details={"key": spec})
        name = match.group("name")
        if name.startswith("`") and name.endswith("`"):
            name = name[1:-1]
        direction = match.group("dir")
        is_desc = direction.lower().startswith("desc") if direction else descending
        null_pos = (match.group("nulls") or nulls).lower()
        return SortSpec(name, is_desc, check_choice(null_pos, ("auto", "first", "last"), "nulls"), None, case_sensitive)
    if isinstance(spec, Mapping):
        unknown = sorted(set(spec) - {"column", "expr", "descending", "nulls", "case_sensitive"})
        if unknown:
            raise TransformError(f"unknown sort key option(s): {', '.join(unknown)}")
        if ("column" in spec) == ("expr" in spec):
            raise TransformError("a sort key mapping needs exactly one of 'column' or 'expr'", details={"key": dict(spec)})
        expr = resolve(spec["expr"], option="sort expression") if "expr" in spec else None
        return SortSpec(
            spec.get("column"),
            bool(spec.get("descending", descending)),
            check_choice(spec.get("nulls", nulls), ("auto", "first", "last"), "nulls"),
            expr,
            bool(spec.get("case_sensitive", case_sensitive)),
        )
    if callable(spec):
        return SortSpec(None, descending, nulls, resolve(spec, option="sort key"), case_sensitive)
    raise TransformError(f"invalid sort key {spec!r}", details={"key": repr(spec)})


def parse_sort_keys(
    by: Any,
    descending: bool | Sequence[bool] = False,
    nulls: str = "auto",
    case_sensitive: bool = True,
) -> list[SortSpec]:
    """Parse ``by`` (one key or a list) with per-key or shared direction flags."""
    if by is None:
        return []
    items = [by] if isinstance(by, (str, Mapping, SortSpec)) or callable(by) else list(by)
    if isinstance(descending, bool):
        flags = [descending] * len(items)
    else:
        flags = list(descending)
        if len(flags) != len(items):
            raise TransformError(
                f"'descending' has {len(flags)} flags for {len(items)} sort keys",
                details={"keys": len(items), "flags": len(flags)},
            )
    return [parse_sort_key(item, descending=flag, nulls=nulls, case_sensitive=case_sensitive) for item, flag in zip(items, flags)]


def sort_key_function(specs: Sequence[SortSpec]) -> Callable[[Row], tuple]:
    """Key function for :func:`sorted` implementing direction and null placement."""
    parts = [(spec.value_getter(), spec.descending, spec.nulls_first) for spec in specs]

    def key(row: Row) -> tuple:
        out = []
        for getter, desc, nulls_first in parts:
            value = getter(row)
            if is_null(value):
                out.append((0 if nulls_first else 2, SortKey(None)))
            else:
                out.append((1, SortKey(value, desc)))
        return tuple(out)

    return key


def sort_rows(rows: Sequence[Row], specs: Sequence[SortSpec], schema: Schema | None = None) -> list[Row]:
    """Stable sort of ``rows`` by ``specs`` (bound to ``schema`` when given)."""
    if schema is not None:
        specs = [spec.bind(schema) for spec in specs]
    if not specs:
        return list(rows)
    return sorted(rows, key=sort_key_function(specs))


@TRANSFORMS.register("sort", aliases=("order_by", "sort_by"))
class Sort(TableTransform):
    """Stable multi-key sort.

    Options:
        by: one key or a list of keys (see module docstring for key syntax).
        descending: default direction, or one flag per key.
        nulls: default null placement: ``auto`` (first ascending, last
            descending), ``first`` or ``last``.
        case_sensitive: compare strings as-is (default) or case-folded.
    """

    name = "sort"

    def __init__(
        self,
        by: Any,
        descending: bool | Sequence[bool] = False,
        nulls: str = "auto",
        case_sensitive: bool = True,
    ) -> None:
        self.by = by
        self.descending = descending
        self.nulls = check_choice(nulls, ("auto", "first", "last"), "nulls")
        self.case_sensitive = bool(case_sensitive)
        self.keys = parse_sort_keys(by, descending, self.nulls, self.case_sensitive)
        if not self.keys:
            raise TransformError("sort needs at least one key in 'by'")

    def process(self, table: Table, ctx: Any = None) -> Table:
        return Table(table.schema, sort_rows(table.rows, self.keys, table.schema), validate=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        for key in self.keys:
            key.bind(input_schema)
        return input_schema

    def describe(self) -> dict[str, Any]:
        info = super().describe()
        info["keys"] = [key.label() for key in self.keys]
        return info
