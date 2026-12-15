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


@TRANSFORMS.register("trim", aliases=("strip",))
class Trim(TextTransform):
    """Remove leading/trailing whitespace (or the given ``chars``).

    Options: ``columns``, ``suffix``, ``chars``, ``side`` (``both``, ``left``, ``right``).
    """

    name = "trim"

    def __init__(self, columns: SelectorSpec = None, chars: str | None = None, side: str = "both", suffix: str | None = None) -> None:
        super().__init__(columns, suffix)
        self.chars = chars
        self.side = check_choice(side, ("both", "left", "right"), "side")

    def convert(self, text: str) -> str:
        if self.side == "left":
            return text.lstrip(self.chars)
        if self.side == "right":
            return text.rstrip(self.chars)
        return text.strip(self.chars)


_TEXT_CASES = {
    "lower": str.lower,
    "upper": str.upper,
    "title": str.title,
    "capitalize": str.capitalize,
    "casefold": str.casefold,
    "swapcase": str.swapcase,
    "sentence": lambda s: s[:1].upper() + s[1:].lower(),
}


@TRANSFORMS.register("text_case", aliases=("change_case",))
class TextCase(TextTransform):
    """Change letter case of values.

    ``style`` is one of ``lower``, ``upper``, ``title``, ``capitalize``,
    ``casefold``, ``swapcase``, ``sentence`` or an identifier style
    (``snake``, ``camel``, ``pascal``, ``kebab``, ``constant``, ``dot``).
    """

    name = "text_case"

    def __init__(self, style: str, columns: SelectorSpec = None, suffix: str | None = None) -> None:
        super().__init__(columns, suffix)
        self.style = check_choice(style, sorted({*_TEXT_CASES, *CASE_STYLES}), "style")

    def convert(self, text: str) -> str:
        if self.style in _TEXT_CASES:
            return _TEXT_CASES[self.style](text)
        return convert_case(text, self.style) if text.strip() else text


_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES_RE = re.compile(r"[^\S\n]+")
_ALL_WS_RE = re.compile(r"\s+")
