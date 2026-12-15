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


@TRANSFORMS.register("normalize_whitespace", aliases=("squish",))
class NormalizeWhitespace(TextTransform):
    """Collapse runs of whitespace into single spaces and trim the ends.

    Options:
        keep_newlines: collapse spaces and tabs but keep line breaks.
        remove_control: delete control characters (except tab and newline).
        empty_as_null: turn strings that end up empty into null.
    """

    name = "normalize_whitespace"

    def __init__(
        self,
        columns: SelectorSpec = None,
        keep_newlines: bool = False,
        remove_control: bool = True,
        empty_as_null: bool = False,
        suffix: str | None = None,
    ) -> None:
        super().__init__(columns, suffix)
        self.keep_newlines = bool(keep_newlines)
        self.remove_control = bool(remove_control)
        self.empty_as_null = bool(empty_as_null)

    def convert(self, text: str) -> str | None:
        if self.remove_control:
            text = _CONTROL_RE.sub("", text)
        text = text.replace(" ", " ")
        if self.keep_newlines:
            lines = [_SPACES_RE.sub(" ", line).strip() for line in text.replace("\r\n", "\n").split("\n")]
            text = "\n".join(lines).strip("\n")
        else:
            text = _ALL_WS_RE.sub(" ", text).strip()
        return None if self.empty_as_null and not text else text


def _compile(pattern: str, ignore_case: bool, option: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        raise TransformError(f"invalid regular expression in {option!r}: {exc}", details={"pattern": pattern}) from None


@TRANSFORMS.register("regex_replace", aliases=("replace",))
class RegexReplace(TextTransform):
    """Replace regex matches (``\\1`` / ``\\g<name>`` back-references allowed).

    Options: ``pattern``, ``replacement``, ``count`` (0 = all), ``ignore_case``,
    ``literal`` (treat ``pattern`` as plain text), ``columns``, ``suffix``.
    """

    name = "regex_replace"

    def __init__(
        self,
        pattern: str,
        replacement: str = "",
        columns: SelectorSpec = None,
        count: int = 0,
        ignore_case: bool = False,
        literal: bool = False,
        suffix: str | None = None,
    ) -> None:
        super().__init__(columns, suffix)
        self.pattern = pattern
        self.replacement = replacement
        self.count = check_int(count, "count", minimum=0)
        self.ignore_case = bool(ignore_case)
        self.literal = bool(literal)
        self._regex = _compile(re.escape(pattern) if literal else pattern, self.ignore_case, "pattern")
        if self.literal:
            self.replacement = replacement.replace("\\", "\\\\")
        try:
            self._regex.sub(self.replacement, "")
        except (re.error, IndexError) as exc:
            raise TransformError(f"invalid replacement {replacement!r}: {exc}") from None

    def convert(self, text: str) -> str:
        return self._regex.sub(self.replacement, text, count=self.count or 0)


@TRANSFORMS.register("regex_extract")
class RegexExtract(TableTransform):
    """Extract regex groups from a column into new columns.

    With ``outputs`` the i-th output receives group i+1 (or the named group
    of the same name).  Without ``outputs``, named groups become columns;
    a pattern without groups writes the whole match to ``<column>_match``.
    ``all_matches`` produces lists of every match instead of the first.
    """

    name = "regex_extract"

    def __init__(
        self,
        column: str,
        pattern: str,
        outputs: str | Sequence[str] | None = None,
        all_matches: bool = False,
        ignore_case: bool = False,
    ) -> None:
        self.column = column
        self.pattern = pattern
        self.ignore_case = bool(ignore_case)
        self._regex = _compile(pattern, self.ignore_case, "pattern")
        self.all_matches = bool(all_matches)
        names = as_list(outputs, "outputs")
        group_names = sorted(self._regex.groupindex, key=lambda group: self._regex.groupindex[group])
        if not names:
            names = group_names or [f"{column}_match"]
        groups = self._regex.groups
        if groups and len(names) > groups:
            raise TransformError(f"regex_extract has {len(names)} outputs but the pattern has {groups} group(s)")
        self.outputs = names
        self._selectors: list[int | str] = []
        for i, name in enumerate(names):
            if name in self._regex.groupindex:
                self._selectors.append(name)
            else:
                self._selectors.append(i + 1 if groups else 0)

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.field(self.column)
        dtype = DataType.LIST if self.all_matches else DataType.STRING
        schema = input_schema
        for name in self.outputs:
            schema = schema.replace(Field(name, dtype))
        return schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        names = schema.names
        rows: list[Row] = []
        for row in table.rows:
            value = row[self.column]
            out = dict(row)
            text = None if is_null(value) else str(value)
            if self.all_matches:
                matches = list(self._regex.finditer(text)) if text is not None else None
                for name, selector in zip(self.outputs, self._selectors):
                    out[name] = None if matches is None else [m.group(selector) for m in matches]
            else:
                match = self._regex.search(text) if text is not None else None
                for name, selector in zip(self.outputs, self._selectors):
                    out[name] = match.group(selector) if match else None
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)


_Form = Literal["NFC", "NFD", "NFKC", "NFKD"]


@TRANSFORMS.register("unicode_normalize", aliases=("strip_accents",))
class UnicodeNormalize(TextTransform):
    """Apply Unicode normalisation, optionally removing accents.

    Options:
        form: ``NFC`` (default), ``NFD``, ``NFKC`` or ``NFKD``.
        strip_accents: remove combining marks (``café`` -> ``cafe``).
        ascii_only: drop every remaining non-ASCII character.
    """

    name = "unicode_normalize"

    def __init__(
        self,
        columns: SelectorSpec = None,
        form: str = "NFC",
        strip_accents: bool = False,
        ascii_only: bool = False,
        suffix: str | None = None,
    ) -> None:
        super().__init__(columns, suffix)
        self.form = check_choice(form, ("nfc", "nfd", "nfkc", "nfkd"), "form").upper()
        self.strip_accents = bool(strip_accents)
        self.ascii_only = bool(ascii_only)

    def convert(self, text: str) -> str:
        if self.strip_accents or self.ascii_only:
            decomposed = unicodedata.normalize("NFKD", text)
            text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
        text = unicodedata.normalize(cast(_Form, self.form), text)
        if self.ascii_only:
            text = text.encode("ascii", "ignore").decode("ascii")
        return text


@TRANSFORMS.register("pad")
class Pad(TextTransform):
    """Pad values to a fixed width (``side``: ``left``, ``right`` or ``center``).

    ``truncate`` also shortens longer values to ``width``.  Non-string values
    are converted with ``str`` first when ``stringify`` is set.
    """

    name = "pad"

    def __init__(
        self,
        width: int,
        columns: SelectorSpec = None,
        fill: str = " ",
        side: str = "left",
        truncate: bool = False,
        stringify: bool = False,
        suffix: str | None = None,
    ) -> None:
        super().__init__(columns, suffix)
        self.width = check_int(width, "width", minimum=0) or 0
        if not isinstance(fill, str) or len(fill) != 1:
            raise TransformError("pad 'fill' must be a single character", details={"fill": fill})
        self.fill = fill
        self.side = check_choice(side, ("left", "right", "center"), "side")
        self.truncate = bool(truncate)
        self.stringify = bool(stringify)

    def targets(self, schema: Schema) -> list[str]:
        if self.columns is None and not self.stringify:
            return super().targets(schema)
        return select_columns(schema, self.columns, default_all=self.columns is None, allow_empty=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        schema = super().output_schema(input_schema)
        if self.stringify and not self.suffix:
            for name in self.targets(input_schema):
                schema = schema.replace(schema.field(name).with_type(DataType.STRING))
        return schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        if self.stringify:
            targets = set(self.targets(table.schema))
            rows = [
                {k: (str(v) if k in targets and not is_null(v) and not isinstance(v, str) else v) for k, v in row.items()}
                for row in table.rows
            ]
            table = Table(table.schema, rows, validate=False)
        return super().process(table, ctx)

    def convert(self, text: str) -> str:
        if self.side == "left":
            padded = text.rjust(self.width, self.fill)
        elif self.side == "right":
            padded = text.ljust(self.width, self.fill)
        else:
            padded = text.center(self.width, self.fill)
        if self.truncate and len(padded) > self.width:
            return padded[: self.width]
        return padded
