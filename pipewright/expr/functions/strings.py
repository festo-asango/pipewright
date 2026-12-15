"""String functions.

Text arguments accept any scalar: numbers, booleans and dates are converted
with the same rules as the ``||`` operator (``upper(true)`` is ``'TRUE'``).
Positions are 1-based as in SQL.  Regular expressions use Python syntax and
are validated at compile time when the pattern is a constant.
"""

from __future__ import annotations

import re
import string
from typing import Any

from ...core.errors import ExpressionError
from ...core.errors import levenshtein as _levenshtein
from ...core.errors import similarity as _similarity
from ...core.types import DataType
from ..runtime import compile_regex, to_text
from .base import constant_string, scalar

_STRING = DataType.STRING
_INT = DataType.INT
_BOOL = DataType.BOOL


def _int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise ExpressionError(f"{what} must be an integer, got {value!r}")
    return int(value)


@scalar("upper", "s:text", returns=_STRING, category="string", aliases=("ucase",))
def upper(s: Any) -> str:
    """Upper-case text."""
    return to_text(s).upper()


@scalar("lower", "s:text", returns=_STRING, category="string", aliases=("lcase",))
def lower(s: Any) -> str:
    """Lower-case text."""
    return to_text(s).lower()


@scalar("trim", "s:text", "characters:string?", returns=_STRING, category="string", aliases=("btrim",))
def trim(s: Any, characters: str | None = None) -> str:
    """Remove leading and trailing whitespace (or the given characters)."""
    return to_text(s).strip(characters)


@scalar("ltrim", "s:text", "characters:string?", returns=_STRING, category="string")
def ltrim(s: Any, characters: str | None = None) -> str:
    """Remove leading whitespace (or the given characters)."""
    return to_text(s).lstrip(characters)


@scalar("rtrim", "s:text", "characters:string?", returns=_STRING, category="string")
def rtrim(s: Any, characters: str | None = None) -> str:
    """Remove trailing whitespace (or the given characters)."""
    return to_text(s).rstrip(characters)


@scalar("substr", "s:text", "start:int", "length:int?", returns=_STRING, category="string", aliases=("substring",))
def substr(s: Any, start: Any, length: Any = None) -> str:
    """Substring from 1-based ``start`` (negative counts from the end), optionally limited to ``length``."""
    text = to_text(s)
    begin = _int(start, "substr() start")
    if begin > 0:
        index = begin - 1
    elif begin < 0:
        index = max(len(text) + begin, 0)
    else:
        index = 0
    if length is None:
        return text[index:]
    count = _int(length, "substr() length")
    if count < 0:
        raise ExpressionError(f"substr() length must not be negative, got {count}")
    return text[index:index + count]


@scalar("left", "s:text", "n:int", returns=_STRING, category="string")
def left(s: Any, n: Any) -> str:
    """First ``n`` characters (all but the last ``-n`` when negative)."""
    count = _int(n, "left() length")
    text = to_text(s)
    return text[:count] if count >= 0 else text[:max(len(text) + count, 0)]


@scalar("right", "s:text", "n:int", returns=_STRING, category="string")
def right(s: Any, n: Any) -> str:
    """Last ``n`` characters (all but the first ``-n`` when negative)."""
    count = _int(n, "right() length")
    text = to_text(s)
    if count >= 0:
        return text[len(text) - count:] if count else ""
    return text[-count:]


@scalar("replace", "s:text", "old:text", "new:text", returns=_STRING, category="string")
def replace(s: Any, old: Any, new: Any) -> str:
    """Replace every occurrence of ``old`` with ``new``."""
    needle = to_text(old)
    if not needle:
        return to_text(s)
    return to_text(s).replace(needle, to_text(new))


@scalar("split", "s:text", "separator:string?", "limit:int?", returns=DataType.LIST, category="string")
def split(s: Any, separator: str | None = None, limit: Any = None) -> list[str]:
    """Split into a list on ``separator`` (runs of whitespace by default), at most ``limit`` parts.

    A missing or non-positive ``limit`` splits at every separator.
    """
    if separator == "":
        raise ExpressionError("split() separator must not be empty")
    text = to_text(s)
    count = 0 if limit is None else _int(limit, "split() limit")
    if count <= 0:
        return text.split(separator)
    return text.split(separator, count - 1)


@scalar("split_part", "s:text", "separator:string", "n:int", returns=_STRING, category="string")
def split_part(s: Any, separator: str, n: Any) -> str | None:
    """The ``n``-th (1-based, negative from the end) field after splitting; null if absent."""
    if not separator:
        raise ExpressionError("split_part() separator must not be empty")
    parts = to_text(s).split(separator)
    index = _int(n, "split_part() field number")
    if index == 0:
        raise ExpressionError("split_part() field numbers start at 1")
    position = index - 1 if index > 0 else len(parts) + index
    return parts[position] if 0 <= position < len(parts) else None


@scalar("concat", "values:any...", returns=_STRING, category="string", propagate_nulls=False)
def concat(*values: Any) -> str:
    """Concatenate the text of all arguments, skipping nulls."""
    return "".join(to_text(v) for v in values if v is not None)


@scalar("concat_ws", "separator:text", "values:any...", returns=_STRING, category="string", propagate_nulls=False)
def concat_ws(separator: Any, *values: Any) -> str | None:
    """Join the non-null arguments with ``separator`` (null separator gives null)."""
    if separator is None:
        return None
    return to_text(separator).join(to_text(v) for v in values if v is not None)


@scalar("length", "s:sized", returns=_INT, category="string", aliases=("char_length", "character_length"))
def length(s: Any) -> int:
    """Number of characters of a string (or elements of a list or map)."""
    return len(s) if hasattr(s, "__len__") else len(to_text(s))


@scalar("starts_with", "s:text", "prefix:text", returns=_BOOL, category="string", aliases=("startswith",))
def starts_with(s: Any, prefix: Any) -> bool:
    """True if the text starts with ``prefix``."""
    return to_text(s).startswith(to_text(prefix))


@scalar("ends_with", "s:text", "suffix:text", returns=_BOOL, category="string", aliases=("endswith",))
def ends_with(s: Any, suffix: Any) -> bool:
    """True if the text ends with ``suffix``."""
    return to_text(s).endswith(to_text(suffix))


@scalar("contains", "s:text", "needle:text", returns=_BOOL, category="string")
def contains(s: Any, needle: Any) -> bool:
    """True if ``needle`` occurs in the text."""
    return to_text(needle) in to_text(s)


@scalar("strpos", "s:text", "needle:text", returns=_INT, category="string", aliases=("position", "instr"))
def strpos(s: Any, needle: Any) -> int:
    """1-based position of the first occurrence of ``needle``, 0 if absent."""
    return to_text(s).find(to_text(needle)) + 1


def _pad(s: Any, length: Any, fill: Any, at_start: bool, name: str) -> str:
    text = to_text(s)
    width = _int(length, f"{name}() length")
    filler = " " if fill is None else to_text(fill)
    if width <= len(text):
        return text[:max(width, 0)]
    if not filler:
        raise ExpressionError(f"{name}() fill text must not be empty")
    needed = width - len(text)
    padding = (filler * (needed // len(filler) + 1))[:needed]
    return padding + text if at_start else text + padding


@scalar("lpad", "s:text", "length:int", "fill:text?", returns=_STRING, category="string")
def lpad(s: Any, length: Any, fill: Any = None) -> str:
    """Left-pad to ``length`` with ``fill`` (space); longer text is truncated."""
    return _pad(s, length, fill, True, "lpad")


@scalar("rpad", "s:text", "length:int", "fill:text?", returns=_STRING, category="string")
def rpad(s: Any, length: Any, fill: Any = None) -> str:
    """Right-pad to ``length`` with ``fill`` (space); longer text is truncated."""
    return _pad(s, length, fill, False, "rpad")


@scalar("repeat", "s:text", "n:int", returns=_STRING, category="string")
def repeat(s: Any, n: Any) -> str:
    """The text repeated ``n`` times (empty for ``n <= 0``)."""
    count = _int(n, "repeat() count")
    if count > 1_000_000:
        raise ExpressionError("repeat() count is too large")
    return to_text(s) * max(count, 0)


@scalar("reverse", "s:any", returns=lambda types: DataType.LIST if types and types[0] is DataType.LIST else _STRING, category="string")
def reverse(s: Any) -> Any:
    """Reverse a string (or a list)."""
    if isinstance(s, list):
        return s[::-1]
    return to_text(s)[::-1]


@scalar("title", "s:text", returns=_STRING, category="string")
def title(s: Any) -> str:
    """Title-case using Python's rules (``'hello world'`` -> ``'Hello World'``)."""
    return to_text(s).title()


_WORD_RE = re.compile(r"[^\W_]+")


@scalar("initcap", "s:text", returns=_STRING, category="string")
def initcap(s: Any) -> str:
    """Capitalise the first letter of every alphanumeric word and lower-case the rest."""
    return _WORD_RE.sub(lambda m: m.group(0)[:1].upper() + m.group(0)[1:].lower(), to_text(s))


_SPACE_RE = re.compile(r"\s+")


@scalar("squish", "s:text", returns=_STRING, category="string", aliases=("normalize_space",))
def squish(s: Any) -> str:
    """Trim and collapse every run of whitespace into a single space."""
    return _SPACE_RE.sub(" ", to_text(s)).strip()


@scalar("translate", "s:text", "source:text", "target:text", returns=_STRING, category="string")
def translate(s: Any, source: Any, target: Any) -> str:
    """Replace each character of ``source`` by the character at the same position in ``target``.

    Characters of ``source`` beyond the length of ``target`` are deleted.
    """
    src, dst = to_text(source), to_text(target)
    table: dict[int, int | None] = {}
    for index, ch in enumerate(src):
        table.setdefault(ord(ch), ord(dst[index]) if index < len(dst) else None)
    return to_text(s).translate(table)


@scalar("ascii", "s:text", returns=_INT, category="string")
def ascii_(s: Any) -> int | None:
    """Code point of the first character (null for empty text)."""
    text = to_text(s)
    return ord(text[0]) if text else None


@scalar("chr", "code:int", returns=_STRING, category="string")
def chr_(code: Any) -> str:
    """Character with the given unicode code point."""
    value = _int(code, "chr() code point")
    if not 0 <= value <= 0x10FFFF:
        raise ExpressionError(f"chr() code point {value} is outside the unicode range")
    return chr(value)


@scalar("levenshtein", "a:text", "b:text", returns=_INT, category="string", aliases=("edit_distance",))
def levenshtein(a: Any, b: Any) -> int:
    """Number of single-character edits needed to turn ``a`` into ``b``."""
    return _levenshtein(to_text(a), to_text(b))


@scalar("similarity", "a:text", "b:text", returns=DataType.FLOAT, category="string")
def similarity(a: Any, b: Any) -> float:
    """Similarity in [0, 1] derived from the edit distance (1 means identical)."""
    return _similarity(to_text(a), to_text(b))


_SOUNDEX_CODES = {ch: str(code) for code, letters in enumerate(("", "bfpv", "cgjkqsxz", "dt", "l", "mn", "r")) for ch in letters}


@scalar("soundex", "s:text", returns=_STRING, category="string")
def soundex(s: Any) -> str:
    """Four-character American Soundex code (e.g. ``'Robert'`` -> ``'R163'``); empty for no letters."""
    letters = [ch for ch in to_text(s).lower() if "a" <= ch <= "z"]
    if not letters:
        return ""
    code = letters[0].upper()
    previous = _SOUNDEX_CODES.get(letters[0], "")
    for ch in letters[1:]:
        digit = _SOUNDEX_CODES.get(ch, "")
        if digit and digit != previous:
            code += digit
            if len(code) == 4:
                break
        if ch not in "hw":
            previous = digit
    return code.ljust(4, "0")


_FLAG_LETTERS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL, "x": re.VERBOSE}


def _regex(pattern: Any, flags: str | None = None) -> re.Pattern[str]:
    text = to_text(pattern)
    if not flags:
        return compile_regex(text)
    value = 0
    for letter in flags:
        if letter not in _FLAG_LETTERS:
            raise ExpressionError(f"unknown regex flag {letter!r}; use any of 'imsx'")
        value |= _FLAG_LETTERS[letter]
    try:
        return re.compile(text, value)
    except re.error as exc:
        raise ExpressionError(f"invalid regular expression {text!r}: {exc}") from None


def _check_regex(args: list[Any]) -> str | None:
    pattern = constant_string(args, 1)
    if pattern is None:
        return None
    try:
        re.compile(pattern)
    except re.error as exc:
        return f"invalid regular expression {pattern!r}: {exc}"
    return None


@scalar(
    "regex_match",
    "s:text",
    "pattern:string",
    "flags:string?",
    returns=_BOOL,
    category="string",
    aliases=("regexp_like", "rlike"),
    validator=_check_regex,
)
def regex_match(s: Any, pattern: Any, flags: str | None = None) -> bool:
    """True if ``pattern`` matches anywhere in the text (flags: ``i``, ``m``, ``s``, ``x``)."""
    return _regex(pattern, flags).search(to_text(s)) is not None


@scalar(
    "regex_extract",
    "s:text",
    "pattern:string",
    "group:int?",
    returns=_STRING,
    category="string",
    aliases=("regexp_extract", "regexp_substr"),
    validator=_check_regex,
)
def regex_extract(s: Any, pattern: Any, group: Any = None) -> str | None:
    """First match of ``pattern``: the given group, else group 1 if the pattern has groups, else the whole match."""
    regex = _regex(pattern)
    match = regex.search(to_text(s))
    if match is None:
        return None
    if group is None:
        index = 1 if regex.groups else 0
    else:
        index = _int(group, "regex_extract() group")
        if not 0 <= index <= regex.groups:
            raise ExpressionError(f"regex_extract() group {index} does not exist; the pattern has {regex.groups}")
    return match.group(index)


@scalar(
    "regex_replace",
    "s:text",
    "pattern:string",
    "replacement:text",
    "flags:string?",
    returns=_STRING,
    category="string",
    aliases=("regexp_replace",),
    validator=_check_regex,
)
def regex_replace(s: Any, pattern: Any, replacement: Any, flags: str | None = None) -> str:
    """Replace every match of ``pattern``; ``\\1`` in the replacement refers to group 1."""
    try:
        return _regex(pattern, flags).sub(to_text(replacement), to_text(s))
    except (re.error, IndexError) as exc:
        raise ExpressionError(f"regex_replace(): invalid replacement {replacement!r}: {exc}") from None


class _SafeFormatter(string.Formatter):
    """``str.format`` restricted to positional fields without attribute or item access."""

    def get_field(self, field_name: str, args: Any, kwargs: Any) -> Any:
        if not field_name.isdigit():
            raise ExpressionError(
                f"format() field {{{field_name}}} is not allowed; use {{}} or {{0}}, {{1}} ...",
            )
        return super().get_field(field_name, args, kwargs)

    def format_field(self, value: Any, format_spec: str) -> Any:
        # Nulls render as empty text whatever the format spec says.
        if value is None:
            return ""
        return super().format_field(value, format_spec)


_FORMATTER = _SafeFormatter()


def _check_template(args: list[Any]) -> str | None:
    template = constant_string(args, 0)
    if template is None:
        return None
    try:
        fields = [field for _, field, _, _ in _FORMATTER.parse(template) if field is not None]
    except ValueError as exc:
        return f"invalid format template {template!r}: {exc}"
    for field in fields:
        if field and not field.isdigit():
            return f"format() field {{{field}}} is not allowed; use {{}} or {{0}}, {{1}} ..."
    return None


@scalar(
    "format",
    "template:string",
    "values:any...",
    returns=_STRING,
    category="string",
    propagate_nulls=False,
    validator=_check_template,
)
def format_(template: Any, *values: Any) -> str | None:
    """Fill ``{}`` / ``{0}`` placeholders with format specs, e.g. ``format('{:.2f} kg', w)``.

    Null values render as empty text; a null template gives null.
    """
    if template is None:
        return None
    try:
        return _FORMATTER.format(to_text(template), *values)
    except IndexError:
        raise ExpressionError(f"format() template needs more than the {len(values)} value(s) given") from None
