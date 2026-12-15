"""String cleanup transforms.

Every transform here works on the columns chosen by ``columns`` (a
selection spec, default: all string columns).  Values are rewritten in place
unless ``suffix`` is given, in which case results go to ``<column><suffix>``.
Nulls and non-string values pass through unchanged.
"""

from __future__ import annotations

import abc
import re
import unicodedata
from typing import Any, Literal, Sequence, cast

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table
from ..core.types import DataType, is_null
from .base import TableTransform, as_list, check_choice, check_int
from .columns import SelectorSpec, select_columns
from .naming import CASE_STYLES, convert_case


class TextTransform(TableTransform):
    """Base class applying :meth:`convert` to every string cell of the selected columns."""

    def __init__(self, columns: SelectorSpec = None, suffix: str | None = None) -> None:
        self.columns = columns
        self.suffix = suffix

    def targets(self, schema: Schema) -> list[str]:
        if self.columns is None:
            return [f.name for f in schema if f.dtype is DataType.STRING]
        return select_columns(schema, self.columns, allow_empty=False)

    @abc.abstractmethod
    def convert(self, text: str) -> Any:
        """Return the cleaned value for one string cell."""

    def output_type(self) -> DataType:
        return DataType.STRING

    def output_schema(self, input_schema: Schema) -> Schema:
        schema = input_schema
        for name in self.targets(input_schema):
            if self.suffix:
                schema = schema.replace(Field(f"{name}{self.suffix}", self.output_type()))
            elif self.output_type() is not DataType.STRING:
                schema = schema.replace(schema.field(name).with_type(self.output_type()))
        return schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        targets = self.targets(table.schema)
        if not targets:
            return table
        schema = self.output_schema(table.schema)
        pairs = [(name, f"{name}{self.suffix}" if self.suffix else name) for name in targets]
        rows: list[Row] = []
        for row in table.rows:
            out = dict(row)
            for source, target in pairs:
                value = row[source]
                out[target] = self.convert(value) if isinstance(value, str) else (None if is_null(value) else value)
            rows.append(out)
        if self.suffix:
            names = schema.names
            rows = [{n: r[n] for n in names} for r in rows]
        return Table(schema, rows, validate=False)
