"""Computed columns."""

from __future__ import annotations

import dataclasses
from typing import Any, Mapping

from ..core.errors import TransformError, TypeCoercionError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType, coerce
from .base import TableTransform, infer_dtype, parse_dtype
from .exprs import RowExpr, resolve


@dataclasses.dataclass
class ColumnDefinition:
    """One derived column: its name, computation and optional declared type."""

    name: str
    expr: RowExpr
    dtype: DataType | None = None

    @classmethod
    def parse(cls, name: str, spec: Any) -> "ColumnDefinition":
        """Accept an expression, callable, constant or ``{"expr": ..., "type": ...}``."""
        if not isinstance(name, str) or not name:
            raise TransformError("derived column names must be non-empty strings", details={"name": name})
        option = f"columns.{name}"
        if isinstance(spec, Mapping):
            unknown = sorted(set(spec) - {"expr", "value", "type"})
            if unknown:
                raise TransformError(
                    f"derived column {name!r} has unknown key(s): {', '.join(unknown)}",
                    details={"column": name, "allowed": ["expr", "value", "type"]},
                )
            if ("expr" in spec) == ("value" in spec):
                raise TransformError(f"derived column {name!r} needs exactly one of 'expr' or 'value'")
            if "expr" in spec:
                expr = resolve(spec["expr"], option=option)
            elif isinstance(spec["value"], str):
                # ``value`` is always a literal, so strings are not compiled.
                literal = spec["value"]
                expr = RowExpr(lambda row, _v=literal: _v, option=option)
                expr.output_type = DataType.STRING
            else:
                expr = RowExpr(spec["value"], option=option, allow_constant=True)
            dtype = parse_dtype(spec["type"], f"{option}.type") if spec.get("type") is not None else None
            return cls(name, expr, dtype)
        return cls(name, resolve(spec, option=option, allow_constant=True))


@TRANSFORMS.register("derive", aliases=("with_columns", "mutate"))
class Derive(TableTransform):
    """Add or replace columns computed from expressions, in order.

    Definitions are evaluated left to right on a working copy of each row, so
    later definitions can refer to columns created by earlier ones::

        Derive({"net": "gross - tax", "margin": "net / gross"})

    Each value is an expression string, a callable taking the row dict, a
    constant, or ``{"expr": ..., "type": "float"}`` / ``{"value": ...}``.

    Options:
        columns: ordered mapping of output name -> definition.
        types: optional mapping of output name -> declared type; values are
            coerced to it.
        overwrite: allow replacing existing input columns (default true).
        on_error: ``"raise"`` (default) or ``"null"``: what to do when a value
            cannot be coerced to the declared type.
    """

    name = "derive"

    def __init__(
        self,
        columns: Mapping[str, Any],
        types: Mapping[str, Any] | None = None,
        overwrite: bool = True,
        on_error: str = "raise",
    ) -> None:
        if not isinstance(columns, Mapping) or not columns:
            raise TransformError("derive needs a non-empty mapping of column definitions")
        self.columns = dict(columns)
        self.definitions = [ColumnDefinition.parse(name, spec) for name, spec in columns.items()]
        self.types = dict(types or {})
        for name, dtype in self.types.items():
            if name not in self.columns:
                raise TransformError(f"derive 'types' mentions {name!r}, which is not a derived column")
        for definition in self.definitions:
            if definition.name in self.types:
                definition.dtype = parse_dtype(self.types[definition.name], f"types.{definition.name}")
        self.overwrite = bool(overwrite)
        if on_error not in ("raise", "null"):
            raise TransformError(f"derive on_error must be 'raise' or 'null', got {on_error!r}")
        self.on_error = on_error

    def _bind(self, schema: Schema) -> tuple[list[RowExpr], list[DataType]]:
        exprs: list[RowExpr] = []
        hints: list[DataType] = []
        working = schema
        for definition in self.definitions:
            if not self.overwrite and definition.name in schema:
                raise TransformError(
                    f"derive would overwrite existing column {definition.name!r} (overwrite=false)",
                    details={"column": definition.name},
                )
            bound = definition.expr.bind(working)
            hint = definition.dtype or bound.output_type
            exprs.append(bound)
            hints.append(hint)
            working = working.replace(_field(working, definition.name, hint))
        return exprs, hints

    def process(self, table: Table, ctx: Any = None) -> Table:
        exprs, hints = self._bind(table.schema)
        names = [d.name for d in self.definitions]
        declared = [d.dtype for d in self.definitions]
        outputs: list[dict[str, Any]] = []
        for index, row in enumerate(table.rows):
            working = dict(row)
            for name, expr, dtype in zip(names, exprs, declared):
                value = expr.evaluate(working, index)
                if dtype is not None:
                    value = self._coerce(value, dtype, name, index)
                working[name] = value
            outputs.append(working)
        schema = table.schema
        for name, hint in zip(names, hints):
            dtype = infer_dtype((r[name] for r in outputs), hint)
            schema = schema.replace(_field(schema, name, dtype))
        order = schema.names
        return Table(schema, [{n: r[n] for n in order} for r in outputs], validate=False)

    def _coerce(self, value: Any, dtype: DataType, name: str, index: int) -> Any:
        try:
            return coerce(value, dtype)
        except TypeCoercionError as exc:
            if self.on_error == "null":
                return None
            raise TransformError(
                f"derived column {name!r} on row {index}: {exc.message}",
                details={"column": name, "row": index, "type": dtype.value},
            ) from exc

    def output_schema(self, input_schema: Schema) -> Schema:
        _, hints = self._bind(input_schema)
        schema = input_schema
        for definition, hint in zip(self.definitions, hints):
            schema = schema.replace(_field(schema, definition.name, hint))
        return schema


def _field(schema: Schema, name: str, dtype: DataType) -> Field:
    existing = schema.get(name)
    return existing.with_type(dtype).with_nullable(True) if existing else Field(name, dtype)
