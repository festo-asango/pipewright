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


def _take(text: str, width: int) -> tuple[str, int]:
    """Longest prefix of ``text`` fitting in ``width`` cells and its width."""
    used = 0
    for index, char in enumerate(text):
        size = char_width(char)
        if used + size > width:
            return text[:index], used
        used += size
    return text, used


def _take_right(text: str, width: int) -> str:
    used = 0
    for index in range(len(text) - 1, -1, -1):
        size = char_width(text[index])
        if used + size > width:
            return text[index + 1 :]
        used += size
    return text


def truncate(text: str, width: int, *, ellipsis: str = "…", side: str = "right") -> str:
    """Shorten ``text`` to at most ``width`` cells, marking the cut with ``ellipsis``.

    ``side`` chooses which part is removed: ``right`` (keep the start),
    ``left`` (keep the end, useful for paths) or ``middle``.
    """
    if width < 0:
        raise ConfigError("width must not be negative", details={"width": width})
    if display_width(text) <= width:
        return text
    marker_width = display_width(ellipsis)
    if width <= marker_width:
        return _take(ellipsis, width)[0]
    room = width - marker_width
    if side == "right":
        return _take(text, room)[0] + ellipsis
    if side == "left":
        return ellipsis + _take_right(text, room)
    if side == "middle":
        head = _take(text, (room + 1) // 2)[0]
        tail = _take_right(text, room // 2)
        return head + ellipsis + tail
    raise ConfigError(f"unknown truncation side {side!r}; expected right, left or middle")


def pad(text: str, width: int, align: Alignment | str = Alignment.LEFT, fill: str = " ") -> str:
    """Pad ``text`` with ``fill`` to exactly ``width`` cells (longer text is returned unchanged)."""
    gap = width - display_width(text)
    if gap <= 0:
        return text
    alignment = Alignment.parse(align)
    if alignment is Alignment.RIGHT:
        return fill * gap + text
    if alignment is Alignment.CENTER:
        left = gap // 2
        return fill * left + text + fill * (gap - left)
    return text + fill * gap


def _split_words(line: str) -> list[str]:
    return [word for word in line.split(" ") if word]


def _break_word(word: str, width: int) -> list[str]:
    pieces = []
    while display_width(word) > width:
        head, used = _take(word, width)
        if not head:  # a single double-width char in a one-cell column
            head = word[0]
        pieces.append(head)
        word = word[len(head) :]
    if word:
        pieces.append(word)
    return pieces


def wrap(
    text: str,
    width: int,
    *,
    break_long_words: bool = True,
    initial_indent: str = "",
    subsequent_indent: str = "",
) -> list[str]:
    """Word-wrap ``text`` to ``width`` cells, keeping explicit line breaks.

    Unlike :mod:`textwrap` this measures display width, so wide characters
    are accounted for.  Words longer than the available width are split
    when ``break_long_words`` is true and overflow otherwise.  Blank input
    lines are preserved as empty strings.
    """
    if width < 1:
        raise ConfigError("wrap width must be at least 1", details={"width": width})
    lines: list[str] = []
    room = max(1, width - max(display_width(initial_indent), display_width(subsequent_indent)))
    for paragraph in clean(text, newlines="\n").split("\n"):
        lead = initial_indent if not lines else subsequent_indent
        words = _split_words(paragraph)
        if not words:
            lines.append(lead.rstrip())
            continue
        current, used, started = lead, display_width(lead), False
        for word in words:
            pieces = _break_word(word, room) if break_long_words and display_width(word) > room else [word]
            for piece in pieces:
                size = display_width(piece)
                if not started:
                    current, used, started = current + piece, used + size, True
                elif used + 1 + size <= width:
                    current, used = f"{current} {piece}", used + 1 + size
                else:
                    lines.append(current)
                    current, used = subsequent_indent + piece, display_width(subsequent_indent) + size
        lines.append(current)
    return lines


def indent(text: str, prefix: str, *, first: str | None = None) -> str:
    """Prefix every line (``first`` overrides the prefix of the first line)."""
    out = []
    for index, line in enumerate(text.split("\n")):
        lead = first if index == 0 and first is not None else prefix
        out.append((lead + line).rstrip() if line else lead.rstrip())
    return "\n".join(out)


def fit_widths(natural: Sequence[int], available: int, minimum: Sequence[int] | int = 3) -> list[int]:
    """Shrink column widths so that their sum does not exceed ``available``.

    Columns keep their natural width when everything fits.  Otherwise the
    widest columns are reduced first (water-filling), never below their
    minimum, so narrow columns such as ids and flags stay readable.  If even
    the minimums do not fit, the minimums are returned.
    """
    widths = list(natural)
    minimums = [minimum] * len(widths) if isinstance(minimum, int) else list(minimum)
    if len(minimums) != len(widths):
        raise ConfigError("minimum widths must match the number of columns")
    minimums = [min(m, w) for m, w in zip(minimums, widths)]
    excess = sum(widths) - available
    if excess <= 0:
        return widths
    if sum(minimums) >= available:
        return minimums
    while excess > 0:
        shrinkable = [i for i, w in enumerate(widths) if w > minimums[i]]
        if not shrinkable:
            break
        top = max(widths[i] for i in shrinkable)
        leaders = [i for i in shrinkable if widths[i] == top]
        runner_up = max((widths[i] for i in shrinkable if widths[i] < top), default=0)
        floor = max(runner_up, max(minimums[i] for i in leaders))
        step = min(top - floor, -(-excess // len(leaders))) or 1
        for i in leaders:
            if excess <= 0:
                break
            cut = min(step, widths[i] - minimums[i], excess)
            widths[i] -= cut
            excess -= cut
    return widths


def underline(text: str, char: str = "=") -> str:
    """A rule of ``char`` as wide as the longest line of ``text``."""
    width = max((display_width(line) for line in text.split("\n")), default=0)
    return char * max(width, 1)
