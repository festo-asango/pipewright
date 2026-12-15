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
