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


def _segment(grid: list[list[str]], x0: int, y0: int, x1: int, y1: int, char: str) -> None:
    """Bresenham line between two grid cells."""
    dx, dy = abs(x1 - x0), -abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx + dy
    while True:
        if grid[y0][x0] == " ":
            grid[y0][x0] = char
        if x0 == x1 and y0 == y1:
            return
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            x0 += sx
        if e2 <= dx:
            err += dx
            y0 += sy


def line_plot(
    series: Sequence[Any] | Mapping[str, Sequence[Any]],
    *,
    xs: Sequence[float] | None = None,
    x_labels: Sequence[str] | None = None,
    width: int = 60,
    height: int = 12,
    unicode: bool = True,
    connect: bool = True,
    formatter: Formatter | None = None,
) -> str:
    """Line (or, with ``connect=False``, scatter) plot on a character grid.

    ``series`` is one sequence of y values or a mapping of name to values.
    ``xs`` gives numeric x positions shared by all series; otherwise points
    are evenly spaced and ``x_labels`` (if given) annotate the x axis.
    Missing values break the line.
    """
    groups = dict(series) if isinstance(series, Mapping) else {"": series}
    data = {name: _numbers(values) for name, values in groups.items()}
    if len(data) > len(_MARKERS[unicode]):
        raise ConfigError(f"at most {len(_MARKERS[unicode])} series fit in a text plot")
    if height < 3 or width < 20:
        raise ConfigError("line plot needs width >= 20 and height >= 3", details={"width": width, "height": height})
    count = max((len(v) for v in data.values()), default=0)
    positions = [float(x) for x in xs] if xs is not None else [float(i) for i in range(count)]
    if xs is not None and any(len(v) != len(positions) for v in data.values()):
        raise ConfigError("every series needs one value per x position")
    present = [v for values in data.values() for v in values if v is not None]
    if not present:
        return "(no data)"
    ticks = nice_ticks(min(present), max(present), max(2, min(6, height // 2 + 1)))
    fmt = formatter or (lambda v: format_number(v, _tick_decimals(ticks.step)))
    tick_labels = {v: fmt(v) for v in ticks.values}
    label_width = max(display_width(t) for t in tick_labels.values())
    plot_width = width - label_width - 2
    x_low, x_high = (min(positions), max(positions)) if positions else (0.0, 1.0)
    x_span = (x_high - x_low) or 1.0
    y_span = (ticks.stop - ticks.start) or 1.0

    def cell(x: float, y: float) -> tuple[int, int]:
        column = int(round((x - x_low) / x_span * (plot_width - 1)))
        row = int(round((ticks.stop - y) / y_span * (height - 1)))
        return column, row

    grid = [[" "] * plot_width for _ in range(height)]
    markers = _MARKERS[unicode]
    for values, marker in zip(data.values(), markers):
        points = [cell(x, y) if y is not None else None for x, y in zip(positions, values)]
        if connect:
            for start, end in zip(points, points[1:]):
                if start is not None and end is not None:
                    _segment(grid, *start, *end, "·" if unicode else ".")
        for point in points:
            if point is not None:
                grid[point[1]][point[0]] = marker
    rows_with_ticks = {int(round((ticks.stop - v) / y_span * (height - 1))): t for v, t in tick_labels.items()}
    lines = []
    for index, row in enumerate(grid):
        label = rows_with_ticks.get(index, "")
        joint = ("┤" if unicode else "+") if label else ("│" if unicode else "|")
        lines.append(f"{pad(label, label_width, Alignment.RIGHT)} {joint}{''.join(row)}".rstrip())
    lines.append(" " * (label_width + 1) + ("└" if unicode else "+") + ("─" if unicode else "-") * plot_width)
    axis_labels = list(x_labels) if x_labels is not None and xs is None else None
    if axis_labels is None:
        axis_labels = [format_number(x, _tick_decimals(x_span / 4)) for x in positions] if positions else []
    if axis_labels:
        first, last = str(axis_labels[0]), str(axis_labels[-1])
        footer = first + " " * max(1, plot_width - display_width(first) - display_width(last)) + last
        lines.append(" " * (label_width + 2) + footer)
    if len(data) > 1:
        lines.append(" " * (label_width + 2) + _legend(list(data), markers))
    return "\n".join(lines)


def _tick_decimals(step: float) -> int:
    if step <= 0 or step >= 1:
        return 0
    return min(6, max(0, -math.floor(math.log10(step) + 1e-9)))


def render_ascii(spec: ChartSpec, *, width: int | None = None, height: int | None = None, unicode: bool = True) -> str:
    """Draw any :class:`ChartSpec` with the best-suited text chart.

    Bar charts are drawn vertically only when the spec is not horizontal,
    has a single non-negative series and the columns fit; pies become
    horizontal bars of shares.
    """
    total_width = width or min(spec.width or 60, 100)
    rows = height or min(spec.height or 12, 30)
    fmt = parse_format(spec.value_format) if spec.value_format else None
    body = _render_body(spec, total_width, rows, unicode, fmt)
    parts = [spec.title] if spec.title else []
    parts.append(body)
    if spec.y_label and spec.kind in ("line", "scatter"):
        parts.insert(len(parts) - 1, f"[{spec.y_label}]")
    return "\n".join(parts)


def _render_body(spec: ChartSpec, width: int, height: int, unicode: bool, fmt: Formatter | None) -> str:
    kind = spec.kind
    if kind == "sparkline":
        values = spec.series[0].values
        present = [v for v in values if v is not None]
        line = sparkline(values, unicode=unicode)
        if not present:
            return line
        show = fmt or _default_formatter
        return f"{line}  min {show(min(present))}  max {show(max(present))}  last {show(present[-1])}"
    if kind == "histogram":
        return histogram(spec.series[0].values, spec.bins, width=width, unicode=unicode)
    if kind == "pie":
        values = spec.series[0].values
        total = sum(v or 0.0 for v in values)
        shown = fmt or _default_formatter
        return hbar(spec.categories, values, width=width, unicode=unicode, formatter=lambda v: f"{shown(v)} ({format_percent(v / total, 0)})")
    if kind in ("line", "scatter"):
        named = {s.name: s.values for s in spec.series}
        shared_xs = spec.series[0].xs
        if shared_xs is not None and any(s.xs != shared_xs for s in spec.series):
            return "\n\n".join(
                f"{s.name}\n" + line_plot(s.values, xs=s.xs, width=width, height=height, unicode=unicode, connect=kind == "line", formatter=fmt)
                for s in spec.series
            )
        return line_plot(
            named if len(named) > 1 else spec.series[0].values,
            xs=shared_xs,
            x_labels=spec.categories or None,
            width=width,
            height=height,
            unicode=unicode,
            connect=kind == "line",
            formatter=fmt,
        )
    if len(spec.series) > 1:
        return grouped_hbar(spec.categories, {s.name: s.values for s in spec.series}, stacked=spec.stacked, width=width, unicode=unicode, formatter=fmt)
    values = spec.series[0].values
    columns_fit = len(values) * 4 <= width
    if not spec.horizontal and columns_fit and all(v is None or v >= 0 for v in values):
        column = max(1, min(6, width // max(len(values), 1) - 1))
        return vbar(spec.categories, values, height=max(2, height - 3), unicode=unicode, formatter=fmt, column_width=column)
    return hbar(spec.categories, values, width=width, unicode=unicode, formatter=fmt)
