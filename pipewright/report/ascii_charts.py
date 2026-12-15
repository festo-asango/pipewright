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


def hbar(
    labels: Sequence[Any],
    values: Sequence[Any],
    *,
    width: int = 60,
    unicode: bool = True,
    show_values: bool = True,
    formatter: Formatter | None = None,
    sort: bool = False,
    max_label: int = 24,
) -> str:
    """Horizontal bar chart, one row per label.

    Negative values extend left of a zero axis.  ``sort=True`` orders rows
    by descending value.  ``width`` is the total width in cells.
    """
    numbers = _numbers(values)
    if len(labels) != len(numbers):
        raise ConfigError(f"{len(labels)} labels for {len(numbers)} values")
    rows = list(zip([str(label) for label in labels], numbers))
    if sort:
        rows.sort(key=lambda pair: -math.inf if pair[1] is None else pair[1], reverse=True)
    fmt = formatter or _default_formatter
    texts = [fmt(v) if v is not None else "" for _, v in rows] if show_values else ["" for _ in rows]
    label_width = min(max((display_width(label) for label, _ in rows), default=0), max_label)
    value_width = max((display_width(t) for t in texts), default=0)
    area = max(4, width - label_width - value_width - 3)
    present = [v for _, v in rows if v is not None]
    low = min(present + [0.0])
    high = max(present + [0.0])
    span = (high - low) or 1.0
    left = int(round(area * (-low) / span))
    axis = "│" if unicode else "|"
    lines = []
    for (label, value), text in zip(rows, texts):
        head = pad(truncate(label, label_width), label_width)
        if value is None:
            lines.append(f"{head} {' ' * left}{axis}")
            continue
        cells = abs(value) / span * area
        suffix = f" {text}" if text else ""
        if value < 0:
            bar = pad(("█" if unicode else "#") * int(round(cells)), left, Alignment.RIGHT)
            lines.append(f"{head} {bar}{axis}{suffix}".rstrip())
        else:
            lines.append(f"{head} {' ' * left}{axis}{_bar(cells, unicode)}{suffix}".rstrip())
    return "\n".join(lines)


def grouped_hbar(
    categories: Sequence[Any],
    series: Mapping[str, Sequence[Any]],
    *,
    stacked: bool = False,
    width: int = 60,
    unicode: bool = True,
    formatter: Formatter | None = None,
    max_label: int = 24,
) -> str:
    """Horizontal bars for several series: one row per series and category, or one stacked row per category.

    Series are distinguished by fill pattern and a legend line.  Values
    must be non-negative.
    """
    names = list(series)
    if not names:
        raise ConfigError("grouped bar chart needs at least one series")
    fills = _FILLS[unicode]
    if len(names) > len(fills):
        raise ConfigError(f"at most {len(fills)} series can be told apart in a text chart", details={"series": names})
    data = {name: _numbers(series[name]) for name in names}
    for name, values in data.items():
        if len(values) != len(categories):
            raise ConfigError(f"series {name!r} has {len(values)} values for {len(categories)} categories")
        if any(v is not None and v < 0 for v in values):
            raise ConfigError("grouped text bars do not support negative values; use hbar")
    fmt = formatter or _default_formatter
    labels = [str(c) for c in categories]
    label_width = min(max((display_width(c) for c in labels), default=0), max_label)
    if stacked:
        totals = [sum(data[n][i] or 0.0 for n in names) for i in range(len(labels))]
        texts = [fmt(t) for t in totals]
        peak = max(totals + [0.0]) or 1.0
    else:
        texts = [fmt(v) if v is not None else "" for n in names for v in data[n]]
        peak = max([v for n in names for v in data[n] if v is not None] + [0.0]) or 1.0
    value_width = max((display_width(t) for t in texts), default=0)
    area = max(4, width - label_width - value_width - 3)
    axis = "│" if unicode else "|"
    lines = []
    for index, label in enumerate(labels):
        head = pad(truncate(label, label_width), label_width)
        if stacked:
            bar = ""
            for name, fill in zip(names, fills):
                bar += fill * int(round((data[name][index] or 0.0) / peak * area))
            lines.append(f"{head} {axis}{bar} {fmt(totals[index])}".rstrip())
            continue
        for offset, (name, fill) in enumerate(zip(names, fills)):
            value = data[name][index]
            prefix = head if offset == 0 else " " * label_width
            bar = _bar(value / peak * area, unicode, fill) if value is not None else ""
            text = f" {fmt(value)}" if value is not None else ""
            lines.append(f"{prefix} {axis}{bar}{text}".rstrip())
    lines.append(" " * (label_width + 1) + _legend(names, fills))
    return "\n".join(lines)


def vbar(
    labels: Sequence[Any],
    values: Sequence[Any],
    *,
    height: int = 10,
    unicode: bool = True,
    formatter: Formatter | None = None,
    show_values: bool = True,
    column_width: int | None = None,
) -> str:
    """Vertical bar chart (columns) for non-negative values.

    Labels that do not fit under their column are replaced by numbers and
    explained in a key below the chart.
    """
    if height < 2:
        raise ConfigError("vertical bar chart height must be at least 2", details={"height": height})
    numbers = _numbers(values)
    if len(labels) != len(numbers):
        raise ConfigError(f"{len(labels)} labels for {len(numbers)} values")
    if any(v is not None and v < 0 for v in numbers):
        raise ConfigError("vertical text bars do not support negative values; use hbar")
    fmt = formatter or _default_formatter
    texts = [fmt(v) if v is not None else "" for v in numbers]
    names = [str(label) for label in labels]
    width = max(column_width or 1, min(8, max([display_width(t) for t in texts] + [1])))
    peak = max([v for v in numbers if v is not None] + [0.0]) or 1.0
    rows = []
    if show_values:
        rows.append(" ".join(pad(truncate(t, width), width, Alignment.CENTER) for t in texts).rstrip())
    for level in range(height, 0, -1):
        cells = []
        for value in numbers:
            eighths = 0 if value is None else int(round(value / peak * height * 8))
            filled = min(8, max(0, eighths - (level - 1) * 8))
            char = _LEVELS[filled] if unicode else ("#" if filled >= 4 else " ")
            cells.append(char * width)
        rows.append(" ".join(cells).rstrip())
    rows.append(("─" if unicode else "-") * (len(numbers) * (width + 1) - 1))
    fits = all(display_width(name) <= width for name in names)
    keys = names if fits else [str(i + 1) for i in range(len(names))]
    rows.append(" ".join(pad(truncate(k, width), width, Alignment.CENTER) for k in keys).rstrip())
    if not fits:
        rows.extend(f"{i + 1}: {name}" for i, name in enumerate(names))
    return "\n".join(rows)


def sparkline(values: Iterable[Any], *, unicode: bool = True, low: float | None = None, high: float | None = None) -> str:
    """One character per value scaled between ``low`` and ``high`` (data range by default); gaps are spaces."""
    numbers = _numbers(values)
    present = [v for v in numbers if v is not None]
    if not present:
        return " " * len(numbers)
    lo = min(present) if low is None else low
    hi = max(present) if high is None else high
    ramp = _LEVELS[1:] if unicode else _SPARK_ASCII
    out = []
    for value in numbers:
        if value is None:
            out.append(" ")
            continue
        if hi == lo:
            index = len(ramp) // 2
        else:
            index = int(round((min(max(value, lo), hi) - lo) / (hi - lo) * (len(ramp) - 1)))
        out.append(ramp[index])
    return "".join(out)


def histogram(
    values: Iterable[Any],
    bins: int | str = "auto",
    *,
    width: int = 60,
    unicode: bool = True,
    show_percent: bool = False,
) -> str:
    """Histogram drawn as horizontal bars with ``low–high`` bin labels."""
    computed = histogram_bins(values, bins)
    if not computed:
        return "(no numeric values)"
    total = sum(b.count for b in computed)
    labels = [b.label() for b in computed]
    if show_percent:
        return hbar(labels, [b.count for b in computed], width=width, unicode=unicode, formatter=lambda c: f"{int(c)} ({format_percent(c / total, 0)})")
    return hbar(labels, [b.count for b in computed], width=width, unicode=unicode, formatter=lambda c: format_number(int(c)))
