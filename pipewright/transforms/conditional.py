"""Conditional assignment."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table
from ..core.types import DataType, coerce, is_null
from .base import TableTransform, as_list, infer_dtype, parse_dtype
from .exprs import RowExpr, resolve


class _Rule:
    __slots__ = ("when", "value", "expr")

    def __init__(self, when: RowExpr, value: Any = None, expr: RowExpr | None = None) -> None:
        self.when = when
        self.value = value
        self.expr = expr

    def result(self, row: Row, index: int) -> Any:
        return self.expr.evaluate(row, index) if self.expr is not None else self.value


def _parse_rule(position: int, spec: Any) -> _Rule:
    if not isinstance(spec, Mapping) or "when" not in spec:
        raise TransformError(f"case rule {position} must be a mapping with 'when' and 'value' or 'expr'")
    unknown = sorted(set(spec) - {"when", "value", "expr"})
    if unknown:
        raise TransformError(f"case rule {position} has unknown key(s): {', '.join(unknown)}")
    if ("value" in spec) == ("expr" in spec):
        raise TransformError(f"case rule {position} needs exactly one of 'value' (a literal) or 'expr'")
    when = resolve(spec["when"], option=f"rules[{position}].when")
    if "expr" in spec:
        return _Rule(when, expr=resolve(spec["expr"], option=f"rules[{position}].expr"))
    return _Rule(when, value=spec["value"])


@TRANSFORMS.register("case_when", aliases=("case", "conditional"))
class CaseWhen(TableTransform):
    """Assign a column from the first matching rule.

    Example::

        CaseWhen(
            output="tier",
            rules=[
                {"when": "spend >= 1000", "value": "gold"},
                {"when": "spend >= 100", "value": "silver"},
            ],
            default="bronze",
        )

    ``value`` is always a literal; use ``expr`` for a computed result.  Rows
    matching no rule get ``default`` (or ``default_expr``).

    Options:
        output: column to create or overwrite.
        rules: ordered list of ``{"when": ..., "value"/"expr": ...}``.
        default / default_expr: fallback literal or expression.
        dtype: declared output type (values are coerced to it).
    """

    name = "case_when"

    def __init__(
        self,
        output: str,
        rules: Sequence[Mapping[str, Any]],
        default: Any = None,
        default_expr: Any = None,
        dtype: str | None = None,
    ) -> None:
        if not output:
            raise TransformError("case_when needs an 'output' column name")
        if not rules or isinstance(rules, (str, Mapping)):
            raise TransformError("case_when needs a non-empty list of rules")
        if default is not None and default_expr is not None:
            raise TransformError("case_when takes 'default' or 'default_expr', not both")
        self.output = output
        self.rules = list(rules)
        self._rules = [_parse_rule(i, rule) for i, rule in enumerate(rules)]
        self.default = default
        self.default_expr = default_expr
        self._default_expr = resolve(default_expr, option="default_expr") if default_expr is not None else None
        self.dtype = dtype
        self._dtype = parse_dtype(dtype, "dtype") if dtype is not None else None

    def _hint(self) -> DataType:
        if self._dtype is not None:
            return self._dtype
        if any(r.expr is not None for r in self._rules) or self._default_expr is not None:
            return DataType.ANY  # refined from the computed values in process()
        return infer_dtype([*(r.value for r in self._rules), self.default])

    def output_schema(self, input_schema: Schema) -> Schema:
        for rule in self._rules:
            rule.when.bind(input_schema)
            if rule.expr is not None:
                rule.expr.bind(input_schema)
        if self._default_expr is not None:
            self._default_expr.bind(input_schema)
        existing = input_schema.get(self.output)
        hint = self._hint()
        return input_schema.replace(existing.with_type(hint) if existing else Field(self.output, hint))

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        rules = [
            _Rule(r.when.bind(table.schema), r.value, r.expr.bind(table.schema) if r.expr else None) for r in self._rules
        ]
        fallback = self._default_expr.bind(table.schema) if self._default_expr is not None else None
        outputs: list[Row] = []
        for index, row in enumerate(table.rows):
            for rule in rules:
                if rule.when.test(row, index):
                    value = rule.result(row, index)
                    break
            else:
                value = fallback.evaluate(row, index) if fallback is not None else self.default
            if self._dtype is not None and not is_null(value):
                value = coerce(value, self._dtype)
            out = dict(row)
            out[self.output] = value
            outputs.append(out)
        if schema.field(self.output).dtype is DataType.ANY:
            schema = schema.replace(schema.field(self.output).with_type(infer_dtype(r[self.output] for r in outputs)))
        names = schema.names
        return Table(schema, [{n: r[n] for n in names} for r in outputs], validate=False)


@TRANSFORMS.register("coalesce")
class Coalesce(TableTransform):
    """Write the first non-null value among ``columns`` (then ``default``) to ``output``."""

    name = "coalesce"

    def __init__(self, columns: str | Sequence[str], output: str, default: Any = None) -> None:
        self.columns = as_list(columns, "columns", allow_empty=False)
        self.output = output
        self.default = default

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.require(self.columns)
        types = {input_schema.field(c).dtype for c in self.columns}
        dtype = types.pop() if len(types) == 1 else DataType.ANY
        existing = input_schema.get(self.output)
        return input_schema.replace(existing.with_type(dtype) if existing else Field(self.output, dtype))

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        names = schema.names
        rows = []
        for row in table.rows:
            out = dict(row)
            out[self.output] = next((row[c] for c in self.columns if not is_null(row[c])), self.default)
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)
