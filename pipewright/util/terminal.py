"""Terminal styling and layout: ANSI colours, display-width aware padding and boxes.

Width calculations ignore escape sequences and count East Asian wide
characters and emoji as two columns, so tables and boxes line up.
"""

from __future__ import annotations

import dataclasses
import os
import re
import shutil
import sys
import unicodedata
from typing import IO, Any, Mapping

from ..core.errors import ConfigError
from .text import wrap

__all__ = [
    "BOX_STYLES", "Style", "box", "char_width", "pad", "strip_ansi", "style", "supports_color", "terminal_width",
    "truncate_visible", "visible_width",
]

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
RESET = "\x1b[0m"

_COLORS = {"black": 0, "red": 1, "green": 2, "yellow": 3, "blue": 4, "magenta": 5, "cyan": 6, "white": 7}
_ATTRIBUTES = {"bold": 1, "dim": 2, "italic": 3, "underline": 4, "reverse": 7, "strike": 9}

#: Border characters: top-left, horizontal, top-right, vertical, bottom-left, bottom-right.
BOX_STYLES: dict[str, str] = {
    "single": "┌─┐│└┘", "double": "╔═╗║╚╝", "rounded": "╭─╮│╰╯", "heavy": "┏━┓┃┗┛", "ascii": "+-+|++",
}


def supports_color(stream: IO[Any] | None = None, environ: Mapping[str, str] | None = None) -> bool:
    """Whether to write ANSI codes to ``stream`` (stdout by default).

    Honours ``NO_COLOR``, ``FORCE_COLOR``/``CLICOLOR_FORCE``, ``TERM=dumb``
    and finally whether the stream is a TTY.
    """
    env = os.environ if environ is None else environ
    if env.get("NO_COLOR"):
        return False
    for name in ("FORCE_COLOR", "CLICOLOR_FORCE"):
        value = env.get(name)
        if value is not None and value not in ("", "0", "false"):
            return True
    if env.get("TERM") == "dumb":
        return False
    stream = sys.stdout if stream is None else stream
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except ValueError:  # closed stream
        return False


def _color_codes(color: str | int | tuple[int, int, int], background: bool) -> list[str]:
    base = 40 if background else 30
    if isinstance(color, tuple):
        if len(color) != 3 or not all(0 <= c <= 255 for c in color):
            raise ConfigError("RGB colours need three components between 0 and 255", details={"color": color})
        return [str(base + 8), "2", *(str(c) for c in color)]
    if isinstance(color, int):
        if not 0 <= color <= 255:
            raise ConfigError("256-colour index must be between 0 and 255", details={"color": color})
        return [str(base + 8), "5", str(color)]
    name = color.lower().replace("-", "_").replace(" ", "_")
    if name.startswith("#"):
        hex_digits = name[1:]
        if len(hex_digits) == 3:
            hex_digits = "".join(ch * 2 for ch in hex_digits)
        if not re.fullmatch(r"[0-9a-f]{6}", hex_digits):
            raise ConfigError(f"invalid hex colour {color!r}", details={"color": color})
        return _color_codes(tuple(int(hex_digits[i : i + 2], 16) for i in (0, 2, 4)), background)  # type: ignore[arg-type]
    bright = name.startswith("bright_")
    plain = name[7:] if bright else name
    if plain not in _COLORS:
        raise ConfigError(f"unknown colour {color!r}; use a name like 'bright_blue', a 0-255 index, '#rrggbb' or RGB", details={"color": color})
    return [str(base + _COLORS[plain] + (60 if bright else 0))]


@dataclasses.dataclass(frozen=True)
class Style:
    """A reusable combination of colours and text attributes.

    Colours are names (``"red"``, ``"bright_cyan"``), 256-colour indexes,
    ``"#rrggbb"`` strings or RGB tuples.
    """

    fg: str | int | tuple[int, int, int] | None = None
    bg: str | int | tuple[int, int, int] | None = None
    bold: bool = False
    dim: bool = False
    italic: bool = False
    underline: bool = False
    reverse: bool = False
    strike: bool = False

    def codes(self) -> list[str]:
        """SGR parameter codes for this style."""
        codes = [str(code) for name, code in _ATTRIBUTES.items() if getattr(self, name)]
        if self.fg is not None:
            codes += _color_codes(self.fg, background=False)
        if self.bg is not None:
            codes += _color_codes(self.bg, background=True)
        return codes

    def apply(self, text: str, *, enabled: bool | None = None, stream: IO[Any] | None = None) -> str:
        """Wrap ``text`` in escape codes when colour is enabled (auto-detected by default).

        Embedded resets inside ``text`` are followed by this style again so
        that nested styling does not end the outer style early.
        """
        if enabled is None:
            enabled = supports_color(stream)
        codes = self.codes()
        if not enabled or not codes or not text:
            return text
        prefix = f"\x1b[{';'.join(codes)}m"
        return prefix + text.replace(RESET, RESET + prefix) + RESET

    __call__ = apply


Color = str | int | tuple[int, int, int]


def style(text: str, fg: Color | None = None, bg: Color | None = None, *, enabled: bool | None = None, **attributes: bool) -> str:
    """One-off styling: ``style("FAILED", "red", bold=True)``."""
    unknown = set(attributes) - set(_ATTRIBUTES)
    if unknown:
        raise ConfigError(f"unknown text attribute(s): {', '.join(sorted(unknown))}", details={"allowed": sorted(_ATTRIBUTES)})
    return Style(fg=fg, bg=bg, **attributes).apply(text, enabled=enabled)


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI and OSC escape sequences."""
    return _ANSI_RE.sub("", text)


def char_width(ch: str) -> int:
    """Terminal columns used by one character: 0 for combining/control, 2 for wide, else 1."""
    if not ch:
        return 0
    code = ord(ch)
    if code < 32 or 0x7F <= code < 0xA0 or ch in "​‌‍﻿":
        return 0
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def visible_width(text: str) -> int:
    """Display width of ``text`` ignoring escape codes (widest line for multi-line text)."""
    plain = strip_ansi(text)
    if "\n" in plain:
        return max(visible_width(line) for line in plain.split("\n"))
    return sum(char_width(ch) for ch in plain)


def pad(text: str, width: int, align: str = "left", fill: str = " ") -> str:
    """Pad to ``width`` display columns; text that is already wider is returned unchanged."""
    if len(fill) != 1 or char_width(fill) != 1:
        raise ConfigError("pad fill must be a single narrow character", details={"fill": fill})
    gap = width - visible_width(text)
    if gap <= 0:
        return text
    if align == "left":
        return text + fill * gap
    if align == "right":
        return fill * gap + text
    if align == "center":
        left = gap // 2
        return fill * left + text + fill * (gap - left)
    raise ConfigError(f"unknown alignment {align!r}; expected 'left', 'right' or 'center'", details={"align": align})


def truncate_visible(text: str, width: int, ellipsis: str = "…") -> str:
    """Cut ``text`` to ``width`` display columns, keeping escape codes intact (and closing open styles)."""
    if visible_width(text) <= width:
        return text
    room = width - visible_width(ellipsis)
    if room < 0:
        return ellipsis[:width]
    out: list[str] = []
    used = 0
    styled = False
    pos = 0
    while pos < len(text):
        match = _ANSI_RE.match(text, pos)
        if match is not None:
            out.append(match.group(0))
            styled = match.group(0) != RESET
            pos = match.end()
            continue
        w = char_width(text[pos])
        if used + w > room:
            break
        out.append(text[pos])
        used += w
        pos += 1
    return "".join(out) + (RESET if styled else "") + ellipsis


def terminal_width(default: int = 80) -> int:
    """Columns of the attached terminal, honouring ``$COLUMNS``; ``default`` when unknown."""
    return shutil.get_terminal_size((default, 24)).columns


def box(text: str, *, title: str | None = None, border: str = "rounded", padding: int = 1, width: int | None = None,
        align: str = "left", border_style: Style | None = None, enabled: bool | None = None) -> str:
    """Draw a box around ``text``.

    With ``width`` (total width including borders) long lines are wrapped to
    fit; otherwise the box hugs the widest line.  ``title`` is embedded in
    the top border.  ``border_style`` colours the frame only.
    """
    try:
        tl, horizontal, tr, side, bl, br = BOX_STYLES[border]
    except KeyError:
        raise ConfigError(f"unknown box style {border!r}; expected one of {', '.join(BOX_STYLES)}", details={"border": border}) from None
    if padding < 0:
        raise ConfigError("box padding must be non-negative", details={"padding": padding})
    lines = text.split("\n")
    if width is not None:
        inner = width - 2 - 2 * padding
        if inner < 1:
            raise ConfigError("box width too small for its padding", details={"width": width, "padding": padding})
        wrapped: list[str] = []
        for line in lines:
            wrapped.extend(wrap(line, inner, measure=visible_width).split("\n") if line.strip() else [""])
        lines = wrapped
    else:
        inner = max(visible_width(line) for line in lines)
        if title:
            inner = max(inner, visible_width(title) + 3 - 2 * padding)

    def paint(fragment: str) -> str:
        return border_style.apply(fragment, enabled=enabled) if border_style is not None else fragment

    span = inner + 2 * padding
    if title:
        label = f" {truncate_visible(title, max(span - 3, 1))} "
        top = tl + horizontal + label + horizontal * (span - visible_width(label) - 1) + tr
    else:
        top = tl + horizontal * span + tr
    out = [paint(top)]
    space = " " * padding
    for line in lines:
        body = pad(truncate_visible(line, inner), inner, align)
        out.append(paint(side) + space + body + space + paint(side))
    out.append(paint(bl + horizontal * span + br))
    return "\n".join(out)
