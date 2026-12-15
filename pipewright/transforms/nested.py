"""Nested data: exploding lists, splitting strings, flattening/nesting maps, parsing JSON."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table
from ..core.types import DataType, is_null
from .base import TableTransform, as_list, check_choice, check_int, infer_dtype
from .columns import SelectorSpec, select_columns
from .naming import check_unique


def _as_items(value: Any) -> list[Any] | None:
    """List view of a cell for exploding (``None`` for nulls)."""
    if is_null(value):
        return None
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    if isinstance(value, dict):
        return [{"key": k, "value": v} for k, v in value.items()]
    return [value]


@TRANSFORMS.register("explode", aliases=("unnest",))
class Explode(TableTransform):
    """Turn each element of list column(s) into its own row.

    Several columns are exploded in lock-step (element ``i`` of each list
    goes to the same row); lists of different lengths are padded with nulls
    or rejected depending on ``mismatch``.  Maps explode into
    ``{"key": ..., "value": ...}`` entries.

    Options:
        columns: list column(s) to explode.
        keep_empty: emit one row with null for null or empty lists (default
            true); otherwise such rows are dropped.
        index_column: add the element position (0-based).
        mismatch: ``pad`` (default) or ``error`` for unequal list lengths.
    """

    name = "explode"

    def __init__(
        self,
        columns: str | Sequence[str],
        keep_empty: bool = True,
        index_column: str | None = None,
        mismatch: str = "pad",
    ) -> None:
        self.columns = as_list(columns, "columns", allow_empty=False)
        self.keep_empty = bool(keep_empty)
        self.index_column = index_column
        self.mismatch = check_choice(mismatch, ("pad", "error"), "mismatch")

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.require(self.columns)
        schema = Schema(f.with_type(DataType.ANY).with_nullable(True) if f.name in self.columns else f for f in input_schema)
        if self.index_column:
            if self.index_column in schema:
                raise TransformError(f"explode index_column {self.index_column!r} already exists")
            schema = schema.append(Field(self.index_column, DataType.INT))
        return schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        rows: list[Row] = []
        for row_index, row in enumerate(table.rows):
            lists = [_as_items(row[c]) for c in self.columns]
            lengths = {len(items) for items in lists if items is not None}
            if len(lengths) > 1 and self.mismatch == "error":
                raise TransformError(
                    f"explode: lists in {self.columns} have different lengths on row {row_index}",
                    details={"row": row_index, "lengths": sorted(lengths)},
                )
            count = max(lengths, default=0)
            if count == 0:
                if self.keep_empty:
                    out = dict(row)
                    out.update({c: None for c in self.columns})
                    if self.index_column:
                        out[self.index_column] = None
                    rows.append(out)
                continue
            for position in range(count):
                out = dict(row)
                for column, items in zip(self.columns, lists):
                    out[column] = items[position] if items is not None and position < len(items) else None
                if self.index_column:
                    out[self.index_column] = position
                rows.append(out)
        fields = []
        for field in schema:
            if field.name in self.columns:
                field = field.with_type(infer_dtype(r[field.name] for r in rows))
            fields.append(field)
        return Table(Schema(fields), rows, validate=False)


@TRANSFORMS.register("split")
class Split(TableTransform):
    """Split a string column by a separator into a list or several columns.

    Options:
        column: the string column.
        separator: literal separator (default ``","``); ``regex`` treats it
            as a regular expression.
        into: output column names; when given, parts go into these columns
            (missing parts become null, extra parts are joined into the last
            column if ``merge_rest`` is true, otherwise dropped).  Without
            ``into`` a list column named ``output`` is produced.
        output: name of the list column (default: replace ``column``).
        max_splits: maximum number of splits.
        strip: strip whitespace around parts.
        drop_empty: drop empty parts (list output only).
        drop_original: remove ``column`` when splitting into columns.
    """

    name = "split"

    def __init__(
        self,
        column: str,
        separator: str = ",",
        regex: bool = False,
        into: Sequence[str] | None = None,
        output: str | None = None,
        max_splits: int | None = None,
        strip: bool = True,
        drop_empty: bool = False,
        merge_rest: bool = False,
        drop_original: bool = False,
    ) -> None:
        if not separator:
            raise TransformError("split 'separator' must not be empty")
        self.column = column
        self.separator = separator
        self.regex = bool(regex)
        try:
            self._pattern = re.compile(separator if regex else re.escape(separator))
        except re.error as exc:
            raise TransformError(f"invalid split regex {separator!r}: {exc}") from None
        self.into = as_list(into, "into") if into is not None else None
        if self.into is not None and output is not None:
            raise TransformError("split takes 'into' or 'output', not both")
        self.output = output
        self.max_splits = check_int(max_splits, "max_splits", minimum=1, allow_none=True)
        self.strip = bool(strip)
        self.drop_empty = bool(drop_empty)
        self.merge_rest = bool(merge_rest)
        self.drop_original = bool(drop_original)

    def _parts(self, value: Any) -> list[str] | None:
        if is_null(value):
            return None
        text = value if isinstance(value, str) else str(value)
        limit = self.max_splits or 0
        if self.into is not None and self.merge_rest and not limit:
            limit = len(self.into) - 1
        parts = self._pattern.split(text, maxsplit=limit) if limit else self._pattern.split(text)
        if self.strip:
            parts = [p.strip() for p in parts]
        return parts

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.field(self.column)
        if self.into is None:
            target = self.output or self.column
            existing = input_schema.get(target)
            field = existing.with_type(DataType.LIST) if existing else Field(target, DataType.LIST)
            return input_schema.replace(field)
        base = [f for f in input_schema if not (self.drop_original and f.name == self.column)]
        clash = [n for n in self.into if n in {f.name for f in base}]
        if clash:
            raise TransformError(f"split 'into' columns already exist: {clash}")
        return Schema([*base, *(Field(n, DataType.STRING) for n in self.into)])

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        names = schema.names
        rows: list[Row] = []
        for row in table.rows:
            parts = self._parts(row[self.column])
            out = dict(row)
            if self.into is None:
                if parts is not None and self.drop_empty:
                    parts = [p for p in parts if p]
                out[self.output or self.column] = parts
            else:
                parts = parts or []
                for i, name in enumerate(self.into):
                    out[name] = parts[i] if i < len(parts) else None
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)


def flatten_mapping(value: Mapping[str, Any], prefix: str, separator: str, max_depth: int | None, depth: int = 1) -> dict[str, Any]:
    """Flatten nested dicts into ``{"a.b.c": value}`` pairs."""
    flat: dict[str, Any] = {}
    for key, item in value.items():
        name = f"{prefix}{separator}{key}" if prefix else str(key)
        if isinstance(item, Mapping) and item and (max_depth is None or depth < max_depth):
            flat.update(flatten_mapping(item, name, separator, max_depth, depth + 1))
        else:
            flat[name] = item
    return flat


@TRANSFORMS.register("flatten")
class Flatten(TableTransform):
    """Expand map columns into dotted columns (``address.city``...).

    Keys are discovered from the data (in first-seen order), so rows lacking
    a key get null.  Nested maps are expanded recursively up to
    ``max_depth`` levels.

    Options:
        columns: selection spec of map columns (default: all ``map`` columns).
        separator: joins parent and child keys (default ``"."``).
        max_depth: maximum nesting depth to expand.
        keep_original: keep the source map columns.
    """

    name = "flatten"

    def __init__(
        self,
        columns: SelectorSpec = None,
        separator: str = ".",
        max_depth: int | None = None,
        keep_original: bool = False,
    ) -> None:
        self.columns = columns
        self.separator = separator
        self.max_depth = check_int(max_depth, "max_depth", minimum=1, allow_none=True)
        self.keep_original = bool(keep_original)

    def process(self, table: Table, ctx: Any = None) -> Table:
        if self.columns is None:
            targets = [f.name for f in table.schema if f.dtype is DataType.MAP]
        else:
            targets = select_columns(table.schema, self.columns, allow_empty=False)
        if not targets:
            return table
        flattened: list[dict[str, dict[str, Any]]] = []
        discovered: dict[str, list[str]] = {t: [] for t in targets}
        seen: dict[str, set[str]] = {t: set() for t in targets}
        for row_index, row in enumerate(table.rows):
            per_row: dict[str, dict[str, Any]] = {}
            for target in targets:
                value = row[target]
                if is_null(value):
                    per_row[target] = {}
                    continue
                if not isinstance(value, Mapping):
                    raise TransformError(
                        f"flatten: column {target!r} holds a {type(value).__name__} on row {row_index}, expected a map",
                        details={"column": target, "row": row_index},
                    )
                flat = flatten_mapping(value, target, self.separator, self.max_depth)
                per_row[target] = flat
                for key in flat:
                    if key not in seen[target]:
                        seen[target].add(key)
                        discovered[target].append(key)
            flattened.append(per_row)
        names: list[str] = []
        for field in table.schema:
            if field.name in discovered:
                if self.keep_original:
                    names.append(field.name)
                names.extend(discovered[field.name])
            else:
                names.append(field.name)
        check_unique(names, "flatten")
        owners = {key: target for target in targets for key in discovered[target]}
        rows: list[Row] = []
        for row, per_row in zip(table.rows, flattened):
            out: Row = {}
            for name in names:
                owner = owners.get(name)
                out[name] = row[name] if owner is None else per_row[owner].get(name)
            rows.append(out)
        fields = [
            table.schema.field(n) if n not in owners else Field(n, infer_dtype(r[n] for r in rows)) for n in names
        ]
        return Table(Schema(fields), rows, validate=False)


@TRANSFORMS.register("nest", aliases=("pack",))
class Nest(TableTransform):
    """Combine the selected columns into one map column.

    Options:
        columns: selection spec of the columns to pack.
        into: name of the new map column.
        keep_original: keep the packed columns as well.
        skip_nulls: leave null values out of the map.
    """

    name = "nest"

    def __init__(self, columns: SelectorSpec, into: str, keep_original: bool = False, skip_nulls: bool = False) -> None:
        if not into:
            raise TransformError("nest needs an 'into' column name")
        self.columns = columns
        self.into = into
        self.keep_original = bool(keep_original)
        self.skip_nulls = bool(skip_nulls)

    def _packed(self, schema: Schema) -> list[str]:
        return select_columns(schema, self.columns, allow_empty=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        packed = self._packed(input_schema)
        kept = [f for f in input_schema if self.keep_original or f.name not in packed]
        if any(f.name == self.into for f in kept):
            raise TransformError(f"nest target column {self.into!r} already exists")
        return Schema([*kept, Field(self.into, DataType.MAP, nullable=False)])

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        packed = self._packed(table.schema)
        names = schema.names
        rows: list[Row] = []
        for row in table.rows:
            out = {n: row[n] for n in names if n != self.into}
            out[self.into] = {c: row[c] for c in packed if not (self.skip_nulls and is_null(row[c]))}
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)


@TRANSFORMS.register("json_parse", aliases=("from_json",))
class JsonParse(TableTransform):
    """Decode JSON text columns into maps, lists or scalars.

    (Encoding goes the other way with ``cast`` to ``string``, which writes
    maps and lists as JSON.)

    Options:
        columns: selection spec of the JSON columns.
        on_error: ``raise`` (default), ``null`` or ``keep`` (leave the text).
        suffix: write results to ``<column><suffix>`` instead of in place.
    """

    name = "json_parse"

    def __init__(self, columns: SelectorSpec, on_error: str = "raise", suffix: str | None = None) -> None:
        self.columns = columns
        self.on_error = check_choice(on_error, ("raise", "null", "keep"), "on_error")
        self.suffix = suffix

    def process(self, table: Table, ctx: Any = None) -> Table:
        targets = select_columns(table.schema, self.columns, allow_empty=False)
        rows: list[Row] = []
        for index, row in enumerate(table.rows):
            out = dict(row)
            for name in targets:
                value = row[name]
                if isinstance(value, (bytes, bytearray)):
                    value = value.decode("utf-8", errors="replace")
                if isinstance(value, str):
                    try:
                        value = json.loads(value) if value.strip() else None
                    except json.JSONDecodeError as exc:
                        if self.on_error == "raise":
                            raise TransformError(
                                f"json_parse: column {name!r} row {index} is not valid JSON: {exc.msg}",
                                details={"column": name, "row": index, "position": exc.pos},
                            ) from exc
                        value = None if self.on_error == "null" else value
                out[f"{name}{self.suffix}" if self.suffix else name] = value
            rows.append(out)
        schema = table.schema
        for name in targets:
            target = f"{name}{self.suffix}" if self.suffix else name
            dtype = infer_dtype(r[target] for r in rows)
            existing = schema.get(target)
            schema = schema.replace(existing.with_type(dtype) if existing else Field(target, dtype))
        names = schema.names
        return Table(schema, [{n: r[n] for n in names} for r in rows], validate=False)
