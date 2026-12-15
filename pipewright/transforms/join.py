"""Hash joins between two tables.

Supported join types: ``inner``, ``left``, ``right``, ``full`` (outer),
``semi`` (left rows with a match), ``anti`` (left rows without a match) and
``cross`` (Cartesian product).  Keys are compared with SQL semantics: a null
key never matches anything unless ``null_equal`` is set.

Key columns given with ``on`` appear once in the output (for right and full
joins their value comes from whichever side is present).  Other columns that
exist on both sides are disambiguated with ``suffixes``.
"""

from __future__ import annotations

import dataclasses
import itertools
from typing import Any, Iterable, Mapping, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, common_supertype, is_null
from .base import MultiTableTransform, as_list, check_choice
from .columns import SelectorSpec, select_columns
from .naming import check_unique

JOIN_TYPES = ("inner", "left", "right", "full", "semi", "anti", "cross")
_HOW_ALIASES = {
    "outer": "full",
    "full_outer": "full",
    "left_outer": "left",
    "right_outer": "right",
    "left_semi": "semi",
    "left_anti": "anti",
}
CARDINALITIES = ("one_to_one", "one_to_many", "many_to_one", "many_to_many")
_CARDINALITY_ALIASES = {"1:1": "one_to_one", "1:m": "one_to_many", "m:1": "many_to_one", "m:m": "many_to_many"}


@dataclasses.dataclass(frozen=True)
class _OutputColumn:
    name: str
    side: str  # "left" | "right"
    source: str
    #: For coalesced key columns: the right-side column used when no left row exists.
    fallback: str | None = None


@dataclasses.dataclass
class JoinPlan:
    """Resolved key pairs and output column layout for two schemas."""

    left_keys: list[str]
    right_keys: list[str]
    columns: list[_OutputColumn]
    schema: Schema


@TRANSFORMS.register("join", aliases=("merge",))
class Join(MultiTableTransform):
    """Join the ``left`` and ``right`` inputs on one or more key columns.

    Options:
        on: key column(s) present on both sides.
        how: ``inner`` (default), ``left``, ``right``, ``full``/``outer``,
            ``semi``, ``anti`` or ``cross``.
        left_on / right_on: key columns when names differ between sides.
        suffixes: pair appended to clashing non-key column names, default
            ``("", "_right")``.
        validate: expected key cardinality: ``one_to_one``, ``one_to_many``,
            ``many_to_one`` or ``many_to_many`` (also ``1:1``, ``1:m``, ``m:1``).
        null_equal: let null keys match each other.
        right_columns: selection spec limiting which right columns are added.
        indicator: name of an extra column set to ``both``, ``left_only`` or
            ``right_only``.
    """

    name = "join"
    inputs = ("left", "right")

    def __init__(
        self,
        on: str | Sequence[str] | None = None,
        how: str = "inner",
        left_on: str | Sequence[str] | None = None,
        right_on: str | Sequence[str] | None = None,
        suffixes: Sequence[str] = ("", "_right"),
        validate: str | None = None,
        null_equal: bool = False,
        right_columns: SelectorSpec = None,
        indicator: str | None = None,
    ) -> None:
        how_key = str(how).strip().lower()
        self.how = check_choice(_HOW_ALIASES.get(how_key, how_key), JOIN_TYPES, "how")
        self.on = as_list(on, "on")
        self.left_on = as_list(left_on, "left_on")
        self.right_on = as_list(right_on, "right_on")
        if self.on and (self.left_on or self.right_on):
            raise TransformError("join takes either 'on' or 'left_on'/'right_on', not both")
        if self.how == "cross":
            if self.on or self.left_on or self.right_on:
                raise TransformError("a cross join takes no key columns")
        elif self.on:
            self.left_on = self.right_on = list(self.on)
        elif not self.left_on or len(self.left_on) != len(self.right_on):
            raise TransformError(
                "join needs 'on', or 'left_on' and 'right_on' with the same number of columns",
                details={"left_on": self.left_on, "right_on": self.right_on},
            )
        if isinstance(suffixes, str) or len(suffixes) != 2:
            raise TransformError("join 'suffixes' must be a pair of strings", details={"suffixes": suffixes})
        self.suffixes = (str(suffixes[0]), str(suffixes[1]))
        if self.suffixes[0] == self.suffixes[1]:
            raise TransformError("join 'suffixes' must differ so clashing columns stay distinct")
        if validate is not None:
            key = str(validate).strip().lower()
            self.validate: str | None = check_choice(_CARDINALITY_ALIASES.get(key, key), CARDINALITIES, "validate")
        else:
            self.validate = None
        self.null_equal = bool(null_equal)
        self.right_columns = right_columns
        self.indicator = indicator

    # -- planning ---------------------------------------------------------

    def plan(self, left: Schema, right: Schema) -> JoinPlan:
        """Resolve keys and the output layout; raises on unknown columns or clashes."""
        left.require(self.left_on)
        right.require(self.right_on)
        if self.how in ("semi", "anti"):
            left_only = [_OutputColumn(n, "left", n) for n in left.names]
            return JoinPlan(self.left_on, self.right_on, left_only, left)

        merged = {r: l for l, r in zip(self.left_on, self.right_on) if l == r}
        right_names = select_columns(right, self.right_columns, default_all=True)
        right_names = [n for n in right_names if n not in merged]
        clashes = set(left.names) & set(right_names)
        left_suffix, right_suffix = self.suffixes
        columns: list[_OutputColumn] = []
        fields: list[Field] = []
        left_nullable = self.how in ("right", "full")
        right_nullable = self.how in ("left", "full")
        merged_left = {l: r for r, l in merged.items()}
        for field in left:
            name = field.name + left_suffix if field.name in clashes else field.name
            fallback = merged_left.get(field.name) if self.how in ("right", "full") else None
            dtype = field.dtype
            if fallback is not None:
                dtype = common_supertype(field.dtype, right.field(fallback).dtype)
                nullable = field.nullable or right.field(fallback).nullable
            else:
                nullable = field.nullable or left_nullable
            columns.append(_OutputColumn(name, "left", field.name, fallback))
            fields.append(dataclasses.replace(field, name=name, dtype=dtype, nullable=nullable))
        for source in right_names:
            field = right.field(source)
            name = source + right_suffix if source in clashes else source
            columns.append(_OutputColumn(name, "right", source))
            fields.append(dataclasses.replace(field, name=name, nullable=field.nullable or right_nullable))
        if self.indicator:
            if self.indicator in {c.name for c in columns}:
                raise TransformError(f"join indicator column {self.indicator!r} clashes with an output column")
            fields.append(Field(self.indicator, DataType.STRING, nullable=False))
        check_unique((f.name for f in fields), "join")
        return JoinPlan(self.left_on, self.right_on, columns, Schema(fields))

    def output_schema_many(self, schemas: Mapping[str, Schema]) -> Schema | None:
        if "left" not in schemas or "right" not in schemas:
            return None
        return self.plan(schemas["left"], schemas["right"]).schema

    # -- execution --------------------------------------------------------

    def process_many(self, tables: Mapping[str, Table], ctx: Any = None) -> Table:
        left, right = tables["left"], tables["right"]
        plan = self.plan(left.schema, right.schema)
        if self.how == "cross":
            pairs: Iterable[tuple[Row | None, Row | None]] = itertools.product(left.rows, right.rows)
            return self._materialise(plan, pairs)
        left_keys = [self._key(row, plan.left_keys) for row in left.rows]
        right_keys = [self._key(row, plan.right_keys) for row in right.rows]
        if self.validate:
            self._check_cardinality(left_keys, right_keys)
        if self.how in ("semi", "anti"):
            present = {k for k in right_keys if k is not None}
            want = self.how == "semi"
            rows = [row for row, key in zip(left.rows, left_keys) if (key is not None and key in present) == want]
            return Table(left.schema, rows, validate=False)
        if self.how == "right":
            index = _build_index(left_keys)
            unmatched: list[int | None] = [None]
            pairs = [
                (left.rows[i] if i is not None else None, r_row)
                for r_row, key in zip(right.rows, right_keys)
                for i in ((index.get(key) if key is not None else None) or unmatched)
            ]
            return self._materialise(plan, pairs)
        index = _build_index(right_keys)
        matched_right: set[int] = set()
        out_pairs: list[tuple[Row | None, Row | None]] = []
        for l_row, key in zip(left.rows, left_keys):
            matches = index.get(key) if key is not None else None
            if matches:
                matched_right.update(matches)
                out_pairs.extend((l_row, right.rows[j]) for j in matches)
            elif self.how in ("left", "full"):
                out_pairs.append((l_row, None))
        if self.how == "full":
            out_pairs.extend((None, r_row) for j, r_row in enumerate(right.rows) if j not in matched_right)
        return self._materialise(plan, out_pairs)

    def _key(self, row: Row, columns: Sequence[str]) -> tuple | None:
        values = tuple(hashable(row[c]) for c in columns)
        if not self.null_equal and any(is_null(v) for v in values):
            return None
        return values

    def _materialise(self, plan: JoinPlan, pairs: Iterable[tuple[Row | None, Row | None]]) -> Table:
        layout = [(c.name, c.side == "left", c.source, c.fallback) for c in plan.columns]
        indicator = self.indicator
        rows: list[Row] = []
        for l_row, r_row in pairs:
            out: Row = {}
            for name, from_left, source, fallback in layout:
                if from_left:
                    if l_row is not None:
                        out[name] = l_row[source]
                    else:
                        out[name] = r_row[fallback] if fallback is not None and r_row is not None else None
                else:
                    out[name] = r_row[source] if r_row is not None else None
            if indicator:
                out[indicator] = "both" if l_row is not None and r_row is not None else (
                    "left_only" if l_row is not None else "right_only"
                )
            rows.append(out)
        return Table(plan.schema, rows, validate=False)

    def _check_cardinality(self, left_keys: list[tuple | None], right_keys: list[tuple | None]) -> None:
        assert self.validate is not None
        checks = []
        if self.validate in ("one_to_one", "one_to_many"):
            checks.append(("left", left_keys))
        if self.validate in ("one_to_one", "many_to_one"):
            checks.append(("right", right_keys))
        for side, keys in checks:
            duplicates = _duplicate_keys(keys)
            if duplicates:
                shown = [k[0] if len(k) == 1 else list(k) for k in duplicates[:5]]
                raise TransformError(
                    f"join validation {self.validate!r} failed: {len(duplicates)} duplicate key(s) on the {side} "
                    f"side, e.g. {shown}",
                    details={"validate": self.validate, "side": side, "examples": shown},
                )


def _build_index(keys: Sequence[tuple | None]) -> dict[tuple, list[int]]:
    index: dict[tuple, list[int]] = {}
    for position, key in enumerate(keys):
        if key is not None:
            index.setdefault(key, []).append(position)
    return index


def _duplicate_keys(keys: Iterable[tuple | None]) -> list[tuple]:
    seen: set[tuple] = set()
    duplicates: dict[tuple, None] = {}
    for key in keys:
        if key is None:
            continue
        if key in seen:
            duplicates[key] = None
        seen.add(key)
    return list(duplicates)


def join_tables(left: Table, right: Table, ctx: Any = None, **options: Any) -> Table:
    """Convenience wrapper: ``join_tables(orders, customers, on="customer_id", how="left")``."""
    transform = Join.from_options(options)
    assert isinstance(transform, Join)
    return transform.apply_many({"left": left, "right": right}, ctx)
