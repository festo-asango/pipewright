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
