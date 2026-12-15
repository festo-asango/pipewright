"""Column projection: select, drop, rename and reorder."""

from __future__ import annotations

import re
from typing import Any, Mapping

from ..core.errors import ColumnNotFoundError, TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Schema
from ..core.table import Table
from .base import TableTransform, check_choice
from .columns import ColumnSelector, SelectorSpec
from .naming import CASE_STYLES, check_unique, convert_case


def _project(table: Table, schema: Schema, sources: list[str]) -> Table:
    """Build rows for ``schema`` whose i-th column comes from ``sources[i]``."""
    targets = schema.names
    pairs = list(zip(targets, sources))
    rows = [{target: row[source] for target, source in pairs} for row in table.rows]
    return Table(schema, rows, validate=False)


@TRANSFORMS.register("select", aliases=("project",))
class Select(TableTransform):
    """Keep only the selected columns, in selection order.

    ``columns`` is a selection spec (names, globs, ``re:`` regexes,
    ``type:`` selectors, ``!`` exclusions).  A mapping ``{"old": "new"}`` passed
    as ``rename`` renames columns while selecting them.

    Options:
        columns: selection spec; explicit names appear in the given order.
        rename: optional mapping of selected column -> output name.
        ignore_missing: silently skip explicit names that do not exist.
    """

    name = "select"

    def __init__(
        self,
        columns: SelectorSpec,
        rename: Mapping[str, str] | None = None,
        ignore_missing: bool = False,
    ) -> None:
        self.columns = columns
        self._selector = ColumnSelector.parse(columns)
        if self._selector.is_empty:
            raise TransformError("select needs at least one column")
        self.rename = dict(rename or {})
        self.ignore_missing = bool(ignore_missing)

    def _plan(self, schema: Schema) -> tuple[Schema, list[str]]:
        names = self._selector.resolve(schema, ignore_missing=self.ignore_missing, allow_empty=False)
        for old in self.rename:
            if old not in names:
                raise TransformError(
                    f"select cannot rename {old!r}: it is not among the selected columns",
                    details={"column": old, "selected": names},
                )
        outputs = [self.rename.get(n, n) for n in names]
        check_unique(outputs, "select")
        schema_out = Schema(schema.field(n).with_name(out) for n, out in zip(names, outputs))
        return schema_out, names

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema, sources = self._plan(table.schema)
        return _project(table, schema, sources)

    def output_schema(self, input_schema: Schema) -> Schema:
        return self._plan(input_schema)[0]
