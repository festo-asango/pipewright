"""Stacking tables vertically."""

from __future__ import annotations

import functools
from typing import Any, Callable, Mapping, Sequence

from ..core.errors import SchemaError, TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, coerce, common_supertype
from .base import MultiTableTransform, check_choice


@TRANSFORMS.register("union", aliases=("concat", "union_all"))
class Union(MultiTableTransform):
    """Concatenate any number of named inputs, in the order given.

    Modes:

    * ``by_name`` (default): columns are matched by name; the output has the
      union of all columns (first-seen order) and shared columns are widened
      to a common type.  With ``fill_missing=false`` every input must have
      the same set of columns.
    * ``by_position``: columns are matched by position and named after the
      first input; all inputs need the same number of columns.

    Options:
        mode: ``by_name`` or ``by_position``.
        fill_missing: fill columns absent from an input with null (by_name).
        distinct: drop duplicate rows from the result (SQL ``UNION``).
        source_column: add a column holding the input name of every row.
        coerce: convert values to the widened column types.
    """

    name = "union"
    inputs = ("left", "right")
    variadic = True

    def __init__(
        self,
        mode: str = "by_name",
        fill_missing: bool = True,
        distinct: bool = False,
        source_column: str | None = None,
        coerce: bool = True,
    ) -> None:
        self.mode = check_choice(mode, ("by_name", "by_position"), "mode")
        self.fill_missing = bool(fill_missing)
        self.distinct = bool(distinct)
        self.source_column = source_column
        self.coerce = bool(coerce)

    def output_schema_many(self, schemas: Mapping[str, Schema]) -> Schema | None:
        if not schemas:
            return None
        names = list(schemas)
        schema = self._merge([schemas[n] for n in names], names)
        if self.source_column:
            schema = schema.append(Field(self.source_column, DataType.STRING, nullable=False))
        return schema

    def _merge(self, schemas: Sequence[Schema], names: Sequence[str]) -> Schema:
        first = schemas[0]
        if self.mode == "by_position":
            fields = list(first)
            for schema, input_name in zip(schemas[1:], names[1:]):
                if len(schema) != len(first):
                    raise TransformError(
                        f"union by_position: input {input_name!r} has {len(schema)} columns, expected {len(first)}",
                        details={"input": input_name, "columns": schema.names, "expected": first.names},
                    )
                fields = [
                    f.with_type(common_supertype(f.dtype, other.dtype)).with_nullable(f.nullable or other.nullable)
                    for f, other in zip(fields, schema)
                ]
            return Schema(fields)
        merged = first
        for schema, input_name in zip(schemas[1:], names[1:]):
            if not self.fill_missing and set(schema.names) != set(first.names):
                diff = first.diff(schema)
                raise TransformError(
                    f"union by_name: input {input_name!r} has different columns (added {diff['added']}, "
                    f"missing {diff['removed']}); set fill_missing to allow this",
                    details={"input": input_name, **diff},
                )
            try:
                merged = merged.merge(schema, widen=True)
            except SchemaError as exc:
                raise TransformError(f"union cannot merge input {input_name!r}: {exc.message}") from exc
        if self.fill_missing and len(schemas) > 1:
            shared = set.intersection(*(set(s.names) for s in schemas))
            merged = Schema(f if f.name in shared else f.with_nullable(True) for f in merged)
        return merged

    def process_many(self, tables: Mapping[str, Table], ctx: Any = None) -> Table:
        names = list(tables)
        inputs = [tables[n] for n in names]
        schema = self.output_schema_many({n: t.schema for n, t in tables.items()})
        assert schema is not None
        if self.source_column and self.source_column in self._merge([t.schema for t in inputs], names):
            raise TransformError(f"union source_column {self.source_column!r} already exists in an input")
        targets = [f for f in schema if f.name != self.source_column]
        rows: list[Row] = []
        for input_name, table in zip(names, inputs):
            pairs: list[tuple[str, str | None]]
            if self.mode == "by_position":
                pairs = list(zip((f.name for f in targets), table.columns))
            else:
                pairs = [(f.name, f.name if f.name in table.schema else None) for f in targets]
            converters = self._converters(targets, table.schema, pairs)
            for row in table.rows:
                out: Row = {}
                for (target, source), convert in zip(pairs, converters):
                    value = row[source] if source is not None else None
                    out[target] = convert(value) if convert is not None else value
                if self.source_column:
                    out[self.source_column] = input_name
                rows.append(out)
        if self.distinct:
            seen: set[tuple] = set()
            unique: list[Row] = []
            for row in rows:
                key = tuple(hashable(v) for v in row.values())
                if key not in seen:
                    seen.add(key)
                    unique.append(row)
            rows = unique
        return Table(schema, rows, validate=False)

    def _converters(
        self, targets: Sequence[Field], source_schema: Schema, pairs: Sequence[tuple[str, str | None]]
    ) -> list[Callable[[Any], Any] | None]:
        """Per-column coercion functions, or ``None`` where the type already matches."""
        result: list[Callable[[Any], Any] | None] = []
        for field, (_, source) in zip(targets, pairs):
            if not self.coerce or source is None or field.dtype is DataType.ANY:
                result.append(None)
                continue
            source_type = source_schema.field(source).dtype
            if source_type is field.dtype:
                result.append(None)
            else:
                result.append(functools.partial(coerce, dtype=field.dtype))
        return result


def union_tables(*tables: Table, ctx: Any = None, **options: Any) -> Table:
    """Concatenate positional tables (inputs are named ``t0``, ``t1``...)."""
    transform = Union.from_options(options)
    assert isinstance(transform, Union)
    return transform.apply_many({f"t{i}": table for i, table in enumerate(tables)}, ctx)
