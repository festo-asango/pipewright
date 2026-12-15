"""Type conversion of columns."""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable, Mapping

from ..core.errors import TransformError, TypeCoercionError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType, coerce, is_null
from .base import TableTransform, check_choice, incr_metric, parse_dtype
from .columns import select_columns

_PARSE_TARGETS = (DataType.DATE, DataType.DATETIME, DataType.TIME)


@TRANSFORMS.register("cast", aliases=("convert",))
class Cast(TableTransform):
    """Convert columns to other data types.

    ``types`` maps column selectors to type names, so ``{"amount": "decimal",
    "type:string": "any"}`` or ``{"qty_*": "int"}`` are valid.  Later entries
    win when selectors overlap.

    Options:
        types: mapping of selector -> type name.
        on_error: ``"raise"`` (default), ``"null"`` (replace unconvertible
            values with null) or ``"keep"`` (leave the original value; the
            column type becomes ``any`` so the schema stays truthful).
        strict: reject lossy conversions such as ``1.5 -> int``.
        formats: per-column ``strptime`` formats (a string or a list) tried
            before the default parsers for date/datetime/time targets.
        error_column: if set, add a list column naming the columns that
            failed to convert in each row (requires ``on_error`` other than
            ``"raise"``).
    """

    name = "cast"

    def __init__(
        self,
        types: Mapping[str, Any],
        on_error: str = "raise",
        strict: bool = False,
        formats: Mapping[str, Any] | None = None,
        error_column: str | None = None,
    ) -> None:
        if not isinstance(types, Mapping) or not types:
            raise TransformError("cast needs a non-empty mapping of column -> type")
        self.types = dict(types)
        self._targets = {selector: parse_dtype(t, f"types.{selector}") for selector, t in types.items()}
        self.on_error = check_choice(on_error, ("raise", "null", "keep"), "on_error")
        self.strict = bool(strict)
        self.formats = {name: [fmt] if isinstance(fmt, str) else list(fmt) for name, fmt in (formats or {}).items()}
        self.error_column = error_column
        if error_column and self.on_error == "raise":
            raise TransformError("cast error_column requires on_error 'null' or 'keep'")

    def plan(self, schema: Schema) -> dict[str, DataType]:
        """Resolve selectors to a ``column -> type`` mapping."""
        resolved: dict[str, DataType] = {}
        for selector, dtype in self._targets.items():
            for name in select_columns(schema, selector, allow_empty=False):
                resolved[name] = dtype
        for name in self.formats:
            if name not in resolved:
                raise TransformError(f"cast has formats for {name!r} but no target type for it", details={"column": name})
        return resolved

    def process(self, table: Table, ctx: Any = None) -> Table:
        plan = self.plan(table.schema)
        if self.error_column and self.error_column in table.schema:
            raise TransformError(f"cast error_column {self.error_column!r} already exists")
        converters = {name: self._converter(name, dtype) for name, dtype in plan.items()}
        rows: list[dict[str, Any]] = []
        failures = 0
        kept_raw: set[str] = set()
        for index, row in enumerate(table.rows):
            new_row = dict(row)
            failed: list[str] = []
            for name, convert in converters.items():
                value = row[name]
                try:
                    new_row[name] = convert(value)
                except TypeCoercionError as exc:
                    if self.on_error == "raise":
                        raise TransformError(
                            f"cannot cast column {name!r} on row {index} to {plan[name].value}: {exc.message}",
                            details={"column": name, "row": index, "value": value, "type": plan[name].value},
                        ) from exc
                    failures += 1
                    failed.append(name)
                    if self.on_error == "null":
                        new_row[name] = None
                    else:
                        kept_raw.add(name)
            if self.error_column:
                new_row[self.error_column] = failed
            rows.append(new_row)
        incr_metric(ctx, f"transform.{self.label}.failures", failures)
        schema = self._schema(table.schema, plan, kept_raw)
        order = schema.names
        return Table(schema, [{n: r[n] for n in order} for r in rows], validate=False)

    def _schema(self, schema: Schema, plan: Mapping[str, DataType], kept_raw: set[str]) -> Schema:
        fields = []
        for field in schema:
            if field.name in plan:
                dtype = DataType.ANY if field.name in kept_raw else plan[field.name]
                field = field.with_type(dtype)
                if self.on_error != "raise":
                    field = field.with_nullable(True)
            fields.append(field)
        result = Schema(fields)
        if self.error_column:
            result = result.append(Field(self.error_column, DataType.LIST))
        return result

    def _converter(self, name: str, dtype: DataType) -> Callable[[Any], Any]:
        formats = self.formats.get(name)
        strict = self.strict
        if formats and dtype in _PARSE_TARGETS:
            def convert(value: Any) -> Any:
                if isinstance(value, str) and not is_null(value):
                    parsed = _parse_with_formats(value, formats, dtype)
                    if parsed is not None:
                        return parsed
                return coerce(value, dtype, strict=strict)

            return convert
        return lambda value: coerce(value, dtype, strict=strict)

    def output_schema(self, input_schema: Schema) -> Schema:
        return self._schema(input_schema, self.plan(input_schema), set())


def _parse_with_formats(text: str, formats: list[str], dtype: DataType) -> Any:
    stripped = text.strip()
    for fmt in formats:
        try:
            parsed = _dt.datetime.strptime(stripped, fmt)
        except ValueError:
            continue
        if dtype is DataType.DATE:
            return parsed.date()
        if dtype is DataType.TIME:
            return parsed.time()
        return parsed
    return None
