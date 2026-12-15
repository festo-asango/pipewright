"""Terminal-width aware text helpers used by the plain-text renderers.

Widths are measured in terminal cells: East Asian wide and full-width
characters take two cells and combining marks take none, so tables with
CJK text or accented characters built from combining sequences stay
aligned.
"""

from __future__ import annotations

import enum
import re
import unicodedata
from typing import Sequence

from ..core.errors import ConfigError

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class Alignment(str, enum.Enum):
    """Horizontal alignment of a cell or column."""

    LEFT = "left"
    RIGHT = "right"
    CENTER = "center"

    @classmethod
    def parse(cls, value: "Alignment | str") -> "Alignment":
        if isinstance(value, Alignment):
            return value
        lowered = str(value).strip().lower()
        aliases = {"l": "left", "r": "right", "c": "center", "centre": "center", "<": "left", ">": "right", "^": "center"}
        try:
            return cls(aliases.get(lowered, lowered))
        except ValueError:
            raise ConfigError(f"unknown alignment {value!r}; expected left, right or center") from None


def char_width(char: str) -> int:
    """Cells occupied by a single character in a monospace terminal."""
    if not char:
        return 0
    code = ord(char)
    if code < 32 or 0x7F <= code < 0xA0:
        return 0
    if unicodedata.combining(char) or code in (0x200B, 0x200C, 0x200D, 0xFEFF):
        return 0
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(char) in ("W", "F"):
        return 2
    return 1


def display_width(text: str) -> int:
    """Total terminal cells used by ``text`` (ANSI escape codes count as zero)."""
    if text.isascii() and "\x1b" not in text:
        return sum(1 for ch in text if 32 <= ord(ch) < 127)
    return sum(char_width(ch) for ch in _ANSI_RE.sub("", text))


def clean(text: str, *, tab_size: int = 4, newlines: str = " ") -> str:
    """Normalise text for single-line display.

    Tabs expand to spaces, CR/LF sequences are replaced by ``newlines`` and
    other control characters are removed.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " " * tab_size)
    if newlines != "\n":
        text = text.replace("\n", newlines)
    return _CONTROL_RE.sub("", text)
