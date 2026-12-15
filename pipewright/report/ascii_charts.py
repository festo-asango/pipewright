"""Character-cell charts for terminals, plain-text and Markdown reports.

Every function returns a multi-line string.  With ``unicode=True`` (the
default) bars use block elements with eighth-cell precision and lines use
box-drawing characters; ``unicode=False`` restricts output to ASCII so it
survives any terminal or log file.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..core.errors import ConfigError
from ..core.types import is_null
from .chartspec import ChartSpec
from .colfmt import parse_format
from .numfmt import format_number, format_percent, format_significant
from .scales import histogram_bins, nice_ticks
from .textutil import Alignment, display_width, pad, truncate

Formatter = Callable[[Any], str]

_EIGHTHS = " ▏▎▍▌▋▊▉█"
_LEVELS = " ▁▂▃▄▅▆▇█"
_SPARK_ASCII = "_.-~=*#"
_FILLS = {True: ("█", "▓", "▒", "░", "▚", "▞"), False: ("#", "=", "+", "-", "o", "x")}
_MARKERS = {True: ("●", "◆", "■", "▲", "○", "×"), False: ("*", "o", "+", "x", "#", "@")}


def _default_formatter(value: Any) -> str:
    if isinstance(value, float) and not value.is_integer():
        return format_significant(value, 4)
    return format_number(value)


def _numbers(values: Iterable[Any]) -> list[float | None]:
    out: list[float | None] = []
    for value in values:
        if is_null(value):
            out.append(None)
        elif isinstance(value, bool) or not isinstance(value, (int, float)) and not hasattr(value, "__float__"):
            raise ConfigError(f"chart values must be numeric, got {value!r}")
        else:
            out.append(float(value))
    return out


def _bar(cells: float, unicode: bool, fill: str | None = None) -> str:
    """A horizontal bar ``cells`` long; the first fill gets eighth-cell precision."""
    if cells <= 0:
        return ""
    if not unicode or (fill is not None and fill != "█"):
        return (fill or "#") * int(round(cells))
    full = int(cells)
    eighths = int(round((cells - full) * 8))
    if eighths == 8:
        full, eighths = full + 1, 0
    return "█" * full + (_EIGHTHS[eighths] if eighths else "")


def _legend(names: Sequence[str], symbols: Sequence[str]) -> str:
    return "  ".join(f"{symbol} {name}" for name, symbol in zip(names, symbols))
