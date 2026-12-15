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


@TRANSFORMS.register("drop", aliases=("drop_columns",))
class Drop(TableTransform):
    """Remove the selected columns.

    Options:
        columns: selection spec of the columns to remove.
        ignore_missing: do not fail when an explicitly named column is absent.
    """

    name = "drop"

    def __init__(self, columns: SelectorSpec, ignore_missing: bool = False) -> None:
        self.columns = columns
        self._selector = ColumnSelector.parse(columns)
        self.ignore_missing = bool(ignore_missing)

    def _remaining(self, schema: Schema) -> list[str]:
        dropped = set(self._selector.resolve(schema, ignore_missing=self.ignore_missing))
        return [n for n in schema.names if n not in dropped]

    def process(self, table: Table, ctx: Any = None) -> Table:
        keep = self._remaining(table.schema)
        if len(keep) == table.num_columns:
            return table
        return _project(table, table.schema.select(keep), keep)

    def output_schema(self, input_schema: Schema) -> Schema:
        return input_schema.select(self._remaining(input_schema))


@TRANSFORMS.register("rename")
class Rename(TableTransform):
    """Rename columns by mapping, regex substitution, affixes or case style.

    The steps apply in this order: ``mapping``, ``pattern``/``replacement``
    (regex substitution), ``case``, then ``prefix`` and ``suffix``.  All steps
    except ``mapping`` only touch the columns chosen by ``columns`` (default:
    every column).

    Options:
        mapping: ``{"old": "new"}`` renames.
        prefix / suffix: text added around the selected names.
        case: one of ``snake``, ``camel``, ``pascal``, ``kebab``, ``title``,
            ``constant``, ``dot``, ``lower``, ``upper``.
        pattern / replacement: regex substitution applied to names.
        columns: selection spec restricting the non-mapping steps.
        strict: fail when a ``mapping`` key does not exist (default true).
    """

    name = "rename"

    def __init__(
        self,
        mapping: Mapping[str, str] | None = None,
        prefix: str = "",
        suffix: str = "",
        case: str | None = None,
        pattern: str | None = None,
        replacement: str = "",
        columns: SelectorSpec = None,
        strict: bool = True,
    ) -> None:
        self.mapping = dict(mapping or {})
        for old, new in self.mapping.items():
            if not isinstance(new, str) or not new:
                raise TransformError(f"rename target for {old!r} must be a non-empty string", details={"column": old})
        self.prefix = prefix
        self.suffix = suffix
        self.case = check_choice(case, CASE_STYLES, "case") if case is not None else None
        self.pattern = pattern
        try:
            self._regex = re.compile(pattern) if pattern else None
        except re.error as exc:
            raise TransformError(f"invalid rename pattern {pattern!r}: {exc}", details={"pattern": pattern}) from None
        self.replacement = replacement
        self.columns = columns
        self._selector = ColumnSelector.parse(columns) if columns is not None else ColumnSelector.all()
        self.strict = bool(strict)
        if not (self.mapping or prefix or suffix or self.case or self._regex):
            raise TransformError("rename needs a mapping, prefix, suffix, case or pattern")

    def plan(self, schema: Schema) -> dict[str, str]:
        """Return the full ``old -> new`` mapping for ``schema``."""
        if self.strict:
            for old in self.mapping:
                if old not in schema:
                    raise ColumnNotFoundError(old, schema.names)
        targets = set(self._selector.resolve(schema, ignore_missing=True))
        result: dict[str, str] = {}
        for name in schema.names:
            new = self.mapping.get(name, name)
            if name in targets:
                if self._regex is not None:
                    new = self._regex.sub(self.replacement, new)
                if self.case:
                    new = convert_case(new, self.case)
                new = f"{self.prefix}{new}{self.suffix}"
            if not new:
                raise TransformError(f"renaming {name!r} produced an empty name", details={"column": name})
            result[name] = new
        check_unique(result.values(), "rename")
        return result

    def process(self, table: Table, ctx: Any = None) -> Table:
        mapping = self.plan(table.schema)
        if all(old == new for old, new in mapping.items()):
            return table
        return table.rename(mapping)

    def output_schema(self, input_schema: Schema) -> Schema:
        return input_schema.rename(self.plan(input_schema))


@TRANSFORMS.register("reorder", aliases=("move_columns",))
class Reorder(TableTransform):
    """Move the selected columns to the front, the back, or next to another column.

    Options:
        columns: selection spec of the columns to move (kept in spec order).
        position: ``"first"`` (default), ``"last"``, ``"before"`` or ``"after"``.
        anchor: the reference column for ``before`` / ``after``.
    """

    name = "reorder"

    def __init__(self, columns: SelectorSpec, position: str = "first", anchor: str | None = None) -> None:
        self.columns = columns
        self._selector = ColumnSelector.parse(columns)
        self.position = check_choice(position, ("first", "last", "before", "after"), "position")
        if self.position in ("before", "after") and not anchor:
            raise TransformError(f"reorder with position {self.position!r} needs an 'anchor' column")
        self.anchor = anchor

    def _order(self, schema: Schema) -> list[str]:
        moved = self._selector.resolve(schema, allow_empty=False)
        rest = [n for n in schema.names if n not in moved]
        if self.position == "first":
            return moved + rest
        if self.position == "last":
            return rest + moved
        assert self.anchor is not None
        if self.anchor not in schema:
            raise ColumnNotFoundError(self.anchor, schema.names)
        if self.anchor in moved:
            raise TransformError(f"reorder anchor {self.anchor!r} cannot be one of the moved columns")
        index = rest.index(self.anchor) + (1 if self.position == "after" else 0)
        return rest[:index] + moved + rest[index:]

    def process(self, table: Table, ctx: Any = None) -> Table:
        order = self._order(table.schema)
        if order == table.columns:
            return table
        return _project(table, table.schema.select(order), order)

    def output_schema(self, input_schema: Schema) -> Schema:
        return input_schema.select(self._order(input_schema))
