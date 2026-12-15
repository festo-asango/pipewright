"""Self-contained SVG charts.

:func:`render_svg` draws any :class:`~pipewright.report.chartspec.ChartSpec`
as an SVG string: vertical or horizontal bars (grouped or stacked), multi
series lines, scatter plots, histograms, pies and donuts, and sparklines.
Charts carry ``<title>``/``<desc>`` for screen readers, a native hover
tooltip on every mark, a legend when there are several series and colours
that switch with the reader's light/dark preference.
"""

from __future__ import annotations

import math
from typing import Any, Callable

from ..core.errors import ConfigError
from ..core.ids import stable_hash
from .chartspec import ChartSpec, Series
from .colfmt import parse_format
from .numfmt import format_number, format_percent, format_significant
from .scales import BandScale, LinearScale, Ticks, histogram_bins, nice_ticks
from .svg import (
    MAX_SERIES,
    Element,
    Frame,
    axis_line,
    axis_titles,
    category_axis,
    estimate_width,
    fmt,
    legend,
    legend_height,
    mark,
    root,
    rounded_bar,
    tooltip,
    value_axis,
)

Formatter = Callable[[Any], str]

DEFAULT_SIZE = (640, 360)
SPARKLINE_SIZE = (120, 28)
PIE_SIZE = (480, 320)
_KIND_NAMES = {"bar": "Bar chart", "line": "Line chart", "scatter": "Scatter plot", "histogram": "Histogram", "pie": "Pie chart", "sparkline": "Sparkline"}


def _formatter(spec: ChartSpec) -> Formatter:
    if spec.value_format:
        return parse_format(spec.value_format)
    return lambda v: format_significant(v, 4) if isinstance(v, float) and not v.is_integer() else format_number(v)


def describe(spec: ChartSpec) -> str:
    """Plain-language summary used as the chart's ``<desc>`` when none is given."""
    if spec.description:
        return spec.description
    kind = _KIND_NAMES[spec.kind]
    if spec.kind == "pie" and spec.donut:
        kind = "Donut chart"
    parts = [kind]
    if spec.categories:
        parts.append(f"with {len(spec.categories)} categories")
    if len(spec.series) > 1:
        parts.append(f"and {len(spec.series)} series ({', '.join(s.name for s in spec.series)})")
    text = " ".join(parts) + "."
    values = spec.all_values
    if values:
        show = _formatter(spec)
        text += f" Values range from {show(min(values))} to {show(max(values))}."
    return text


class _Chart:
    """Shared layout state for one chart being drawn."""

    def __init__(self, spec: ChartSpec, width: int, height: int, prefix: str) -> None:
        if len(spec.series) > MAX_SERIES:
            raise ConfigError(f"charts support at most {MAX_SERIES} series", details={"series": len(spec.series)})
        self.spec = spec
        self.width = width
        self.height = height
        self.svg = root(width, height, spec.title, describe(spec), prefix)
        self.show = _formatter(spec)
        self.top = 14.0
        if spec.title:
            self.svg.add(Element("text", spec.title, class_="pw-title", x=16, y=24))
            self.top += 26

    def add_legend(self, names: list[str], colours: list[str | None], *, left: float = 16) -> None:
        if len(names) < 2:
            return
        available = self.width - left - 16
        self.svg.add(legend(names, colours, left, self.top + 10, available))
        self.top += legend_height(names, available) + 4

    def frame(self, left: float, bottom: float, right: float = 16.0) -> Frame:
        frame = Frame(left, self.top + 6, self.width - left - right, self.height - self.top - 6 - bottom)
        if frame.width < 40 or frame.height < 40:
            raise ConfigError("chart is too small for its labels", details={"width": self.width, "height": self.height})
        return frame

    def tick_labels(self, ticks: Ticks) -> list[str]:
        if self.spec.value_format:
            return [self.show(v) for v in ticks.values]
        return ticks.labels(compact=True)


def _colours(series: list[Series]) -> list[str | None]:
    return [s.color for s in series]


def _bar(spec: ChartSpec, width: int, height: int, prefix: str) -> Element:
    chart = _Chart(spec, width, height, prefix)
    chart.add_legend([s.name for s in spec.series], _colours(spec.series))
    low, high = spec.value_range()
    if low < 0 and len(spec.series) == 1:
        low -= (high - low) * 0.08  # room for value labels below negative bars
    ticks = nice_ticks(low, high, 6, include_zero=True)
    labels = chart.tick_labels(ticks)
    label_room = max(estimate_width(t) for t in labels) + 14 + (20 if spec.y_label else 0)
    if spec.horizontal:
        return _horizontal_bars(chart, ticks, labels)
    bottom = 30.0 + (20 if spec.x_label else 0)
    frame = chart.frame(label_room, bottom)
    band = BandScale(spec.categories, (frame.left, frame.right), padding=0.25)
    extra = category_axis(band, frame)[1]
    if extra:
        # Rotated labels hang below the axis and to the left of their bar.
        label_room = max(label_room, extra * 1.19 - band.step / 2 + 8)
        frame = chart.frame(label_room, bottom + extra)
        band = BandScale(spec.categories, (frame.left, frame.right), padding=0.25)
    y = LinearScale((ticks.start, ticks.stop), (frame.bottom, frame.top))
    svg = chart.svg
    svg.add(value_axis(y, ticks, frame, labels=labels))
    svg.add(category_axis(band, frame)[0])
    bars = Element("g", class_="pw-bars")
    count = len(spec.series)
    inner = band.bandwidth if spec.stacked else band.bandwidth / count
    gap = 2.0 if count > 1 and not spec.stacked else 0.0
    for i, category in enumerate(spec.categories):
        base = 0.0
        last_stacked = max((j for j, s in enumerate(spec.series) if s.values[i]), default=-1)
        for j, series in enumerate(spec.series):
            value = series.values[i]
            if value is None:
                continue
            x = band(category) + (0 if spec.stacked else j * inner)
            start, end = (base, base + value) if spec.stacked else (0.0, value)
            y0, y1 = y(start), y(end)
            top, size = min(y0, y1), abs(y0 - y1)
            radius = 4.0 if not spec.stacked or j == last_stacked else 0.0
            path = rounded_bar(x + gap / 2, top, max(inner - gap, 1.0), size, radius=radius, end="top" if value >= 0 else "bottom")
            label = f"{category} · {series.name}: {chart.show(value)}" if count > 1 else f"{category}: {chart.show(value)}"
            bars.add(Element("path", d=path, **mark("bar", j, series.color)).add(tooltip(label)))
            if spec.stacked:
                base += value
        if count == 1 and len(spec.categories) <= 16 and spec.series[0].values[i] is not None:
            value = spec.series[0].values[i]
            assert value is not None
            ty = y(value) - 6 if value >= 0 else y(value) + 14
            bars.add(Element("text", chart.show(value), class_="pw-value", x=band.center(category), y=ty, text_anchor="middle"))
    svg.add(bars)
    svg.add(axis_line(frame, y(0.0)))
    svg.extend(axis_titles(frame, spec.x_label, spec.y_label, height=height))
    return svg


def _horizontal_bars(chart: _Chart, ticks: Ticks, labels: list[str]) -> Element:
    spec = chart.spec
    category_room = min(max(estimate_width(c[:24]) for c in spec.categories) + 14, chart.width * 0.4)
    value_room = max(estimate_width(chart.show(v)) for v in spec.all_values or [0]) + 10
    frame = chart.frame(category_room, 30.0 + (20 if spec.x_label else 0), right=16 + value_room)
    band = BandScale(spec.categories, (frame.top, frame.bottom), padding=0.25)
    x = LinearScale((ticks.start, ticks.stop), (frame.left, frame.right))
    svg = chart.svg
    svg.add(value_axis(x, ticks, frame, orient="bottom", labels=labels))
    svg.add(category_axis(band, frame, orient="left")[0])
    bars = Element("g", class_="pw-bars")
    count = len(spec.series)
    inner = band.bandwidth if spec.stacked else band.bandwidth / count
    for i, category in enumerate(spec.categories):
        base = 0.0
        for j, series in enumerate(spec.series):
            value = series.values[i]
            if value is None:
                continue
            top = band(category) + (0 if spec.stacked else j * inner)
            start, end = (base, base + value) if spec.stacked else (0.0, value)
            x0, x1 = x(start), x(end)
            path = rounded_bar(min(x0, x1), top + 1, abs(x1 - x0), max(inner - 2, 1.0), end="right" if value >= 0 else "left")
            bars.add(Element("path", d=path, **mark("bar", j, series.color)).add(tooltip(f"{category} · {series.name}: {chart.show(value)}")))
            if spec.stacked:
                base += value
            elif count == 1:
                anchor = x1 + 6 if value >= 0 else x1 - 6
                bars.add(Element("text", chart.show(value), class_="pw-value", x=anchor, y=top + inner / 2, dominant_baseline="middle", text_anchor="start" if value >= 0 else "end"))
        if spec.stacked:
            bars.add(Element("text", chart.show(base), class_="pw-value", x=x(base) + 6, y=band.center(category), dominant_baseline="middle"))
    svg.add(bars)
    svg.add(axis_line(frame, x(0.0), vertical=True))
    svg.extend(axis_titles(frame, spec.x_label, spec.y_label, height=chart.height))
    return svg


def _line_path(points: list[tuple[float, float] | None]) -> str:
    """Path data with a new sub-path after every gap."""
    commands = []
    pen_down = False
    for point in points:
        if point is None:
            pen_down = False
            continue
        commands.append(f"{'L' if pen_down else 'M'}{fmt(point[0])},{fmt(point[1])}")
        pen_down = True
    return "".join(commands)


def _x_scale(chart: _Chart, frame_left: float, frame_right: float) -> tuple[LinearScale, Ticks | None, list[str]]:
    spec = chart.spec
    if spec.series[0].xs is not None:
        xs = [x for s in spec.series for x in (s.xs or [])]
        scale, ticks = LinearScale.nice(xs, (frame_left, frame_right), max_ticks=7)
        return scale, ticks, ticks.labels(compact=True)
    count = max(len(s.values) for s in spec.series)
    inset = min(12.0, (frame_right - frame_left) / 10)
    scale = LinearScale((0, max(count - 1, 1)), (frame_left + inset, frame_right - inset))
    return scale, None, list(spec.categories) or [str(i + 1) for i in range(count)]


def _line(spec: ChartSpec, width: int, height: int, prefix: str) -> Element:
    chart = _Chart(spec, width, height, prefix)
    names = [s.name for s in spec.series]
    chart.add_legend(names, _colours(spec.series))
    values = spec.all_values or [0.0]
    ticks = nice_ticks(min(values), max(values), 6)
    labels = chart.tick_labels(ticks)
    left = max(estimate_width(t) for t in labels) + 14 + (20 if spec.y_label else 0)
    direct = 2 <= len(names) <= 4
    right = 16 + (max(estimate_width(n) for n in names) + 10 if direct else 0)
    frame = chart.frame(left, 30.0 + (20 if spec.x_label else 0), right=right)
    y = LinearScale((ticks.start, ticks.stop), (frame.bottom, frame.top))
    x, x_ticks, x_labels = _x_scale(chart, frame.left, frame.right)
    svg = chart.svg
    svg.add(value_axis(y, ticks, frame, labels=labels))
    if x_ticks is not None:
        svg.add(value_axis(x, x_ticks, frame, orient="bottom", grid=False, labels=x_labels))
    else:
        axis = Element("g", class_="pw-category-axis")
        step = max(1, math.ceil(len(x_labels) * max(estimate_width(t) + 8 for t in x_labels) / frame.width))
        for index, label in enumerate(x_labels):
            if index % step == 0:
                axis.add(Element("text", label, x=x(index), y=frame.bottom + 16, text_anchor="middle"))
        svg.add(axis)
    svg.add(axis_line(frame, frame.bottom))
    for j, series in enumerate(spec.series):
        xs = series.xs if series.xs is not None else [float(i) for i in range(len(series.values))]
        points = [(x(px), y(py)) if py is not None else None for px, py in zip(xs, series.values)]
        group = Element("g", class_="pw-series")
        group.add(Element("path", d=_line_path(points), **mark("line", j, series.color)))
        if len(points) <= 60:
            for (px, py), point in zip(zip(xs, series.values), points):
                if point is None:
                    continue
                where = x_labels[int(px)] if x_ticks is None and int(px) < len(x_labels) else format_number(px)
                group.add(Element("circle", cx=point[0], cy=point[1], r=4, **mark("dot", j, series.color)).add(tooltip(f"{series.name} · {where}: {chart.show(py)}")))
        last = next((p for p in reversed(points) if p is not None), None)
        if direct and last is not None:
            group.add(Element("text", series.name, x=last[0] + 8, y=last[1], dominant_baseline="middle"))
        svg.add(group)
    svg.extend(axis_titles(frame, spec.x_label, spec.y_label, height=height))
    return svg


def _scatter(spec: ChartSpec, width: int, height: int, prefix: str) -> Element:
    chart = _Chart(spec, width, height, prefix)
    chart.add_legend([s.name for s in spec.series], _colours(spec.series))
    ys = spec.all_values or [0.0]
    y_ticks = nice_ticks(min(ys), max(ys), 6)
    labels = chart.tick_labels(y_ticks)
    left = max(estimate_width(t) for t in labels) + 14 + (20 if spec.y_label else 0)
    frame = chart.frame(left, 30.0 + (20 if spec.x_label else 0))
    y = LinearScale((y_ticks.start, y_ticks.stop), (frame.bottom, frame.top))
    xs = [px for s in spec.series for px, _ in s.points()] or [0.0]
    x, x_ticks = LinearScale.nice(xs, (frame.left, frame.right), max_ticks=7)
    svg = chart.svg
    svg.add(value_axis(y, y_ticks, frame, labels=labels))
    svg.add(value_axis(x, x_ticks, frame, orient="bottom"))
    svg.add(axis_line(frame, frame.bottom))
    svg.add(axis_line(frame, frame.left, vertical=True))
    for j, series in enumerate(spec.series):
        group = Element("g", class_="pw-series")
        for px, py in series.points():
            label = f"{series.name}: ({format_number(px)}, {chart.show(py)})"
            group.add(Element("circle", cx=x(px), cy=y(py), r=4, fill_opacity=0.85, **mark("dot", j, series.color)).add(tooltip(label)))
        svg.add(group)
    svg.extend(axis_titles(frame, spec.x_label, spec.y_label, height=height))
    return svg


def _histogram(spec: ChartSpec, width: int, height: int, prefix: str) -> Element:
    chart = _Chart(spec, width, height, prefix)
    bins = histogram_bins(spec.series[0].values, spec.bins)
    if not bins:
        chart.svg.add(Element("text", "No numeric values", x=width / 2, y=height / 2, text_anchor="middle"))
        return chart.svg
    counts = [b.count for b in bins]
    x_title = spec.x_label or spec.series[0].name
    y_title = spec.y_label or "count"
    y_ticks = nice_ticks(0, max(counts), 6, include_zero=True)
    y_labels = [format_number(v, 0) for v in y_ticks.values] if y_ticks.step >= 1 else y_ticks.labels()
    left = max(estimate_width(t) for t in y_labels) + 34
    frame = chart.frame(left, 50.0)
    y = LinearScale((y_ticks.start, y_ticks.stop), (frame.bottom, frame.top))
    x = LinearScale((bins[0].low, bins[-1].high), (frame.left, frame.right))
    x_ticks = nice_ticks(bins[0].low, bins[-1].high, 8)
    svg = chart.svg
    svg.add(value_axis(y, y_ticks, frame, labels=y_labels))
    inside = [(v, label) for v, label in zip(x_ticks.values, x_ticks.labels()) if bins[0].low <= v <= bins[-1].high]
    axis = Element("g", class_="pw-value-axis")
    for value, label in inside:
        axis.add(Element("text", label, x=x(value), y=frame.bottom + 16, text_anchor="middle"))
    svg.add(axis)
    bars = Element("g", class_="pw-bars")
    for b in bins:
        if not b.count:
            continue
        x0, x1 = x(b.low), x(b.high)
        path = rounded_bar(x0 + 1, y(b.count), max(x1 - x0 - 2, 1.0), frame.bottom - y(b.count), radius=3)
        bars.add(Element("path", d=path, **mark("bar", 0, spec.series[0].color)).add(tooltip(f"{b.label()}: {format_number(b.count)}")))
    svg.add(bars)
    svg.add(axis_line(frame, frame.bottom))
    svg.extend(axis_titles(frame, x_title, y_title, height=height))
    return svg


def _fold_slices(labels: list[str], values: list[float]) -> tuple[list[str], list[float]]:
    """Keep the largest slices and fold the rest into "Other" so colours stay distinct."""
    if len(values) <= MAX_SERIES:
        return labels, values
    order = sorted(range(len(values)), key=lambda i: -values[i])
    keep = sorted(order[: MAX_SERIES - 1])
    other = sum(values[i] for i in order[MAX_SERIES - 1 :])
    return [labels[i] for i in keep] + ["Other"], [values[i] for i in keep] + [other]


def _arc_point(cx: float, cy: float, radius: float, angle: float) -> tuple[float, float]:
    return cx + radius * math.cos(angle), cy + radius * math.sin(angle)


def _slice_path(cx: float, cy: float, outer: float, inner: float, start: float, end: float) -> str:
    large = 1 if end - start > math.pi else 0
    ox0, oy0 = _arc_point(cx, cy, outer, start)
    ox1, oy1 = _arc_point(cx, cy, outer, end)
    path = f"M{fmt(ox0)},{fmt(oy0)}A{fmt(outer)},{fmt(outer)} 0 {large} 1 {fmt(ox1)},{fmt(oy1)}"
    if inner > 0:
        ix1, iy1 = _arc_point(cx, cy, inner, end)
        ix0, iy0 = _arc_point(cx, cy, inner, start)
        return path + f"L{fmt(ix1)},{fmt(iy1)}A{fmt(inner)},{fmt(inner)} 0 {large} 0 {fmt(ix0)},{fmt(iy0)}Z"
    return path + f"L{fmt(cx)},{fmt(cy)}Z"


def _pie(spec: ChartSpec, width: int, height: int, prefix: str) -> Element:
    chart = _Chart(spec, width, height, prefix)
    labels, values = _fold_slices(list(spec.categories), [v or 0.0 for v in spec.series[0].values])
    total = sum(values)
    entries = [f"{label} ({format_percent(v / total, 0)})" for label, v in zip(labels, values)]
    legend_width = min(max(estimate_width(e) for e in entries) + 34, width * 0.45)
    area_width = width - legend_width - 32
    area_height = height - chart.top - 16
    radius = max(10.0, min(area_width, area_height) / 2)
    cx, cy = 16 + area_width / 2, chart.top + area_height / 2 + 4
    inner = radius * 0.6 if spec.donut else 0.0
    svg = chart.svg
    slices = Element("g", class_="pw-slices")
    angle = -math.pi / 2
    for index, (label, value) in enumerate(zip(labels, values)):
        if value <= 0:
            continue
        sweep = value / total * 2 * math.pi
        text = f"{label}: {chart.show(value)} ({format_percent(value / total, 1)})"
        if sweep >= 2 * math.pi - 1e-9:
            ring = Element("circle", cx=cx, cy=cy, r=(radius + inner) / 2 if inner else radius, **mark("slice", index))
            if inner:
                ring.attrs["style"] = f"fill:none;stroke:var(--c);stroke-width:{fmt(radius - inner)}px"
            slices.add(ring.add(tooltip(text)))
        else:
            slices.add(Element("path", d=_slice_path(cx, cy, radius, inner, angle, angle + sweep), **mark("slice", index)).add(tooltip(text)))
        angle += sweep
    svg.add(slices)
    if spec.donut:
        svg.add(Element("text", chart.show(total), class_="pw-title", x=cx, y=cy, text_anchor="middle", dominant_baseline="middle"))
    key = Element("g", class_="pw-legend")
    lx = width - legend_width - 8
    ly = cy - len(entries) * 10 + 10
    for index, entry in enumerate(entries):
        key.add(Element("rect", x=lx, y=ly + index * 20 - 9, width=12, height=12, rx=2, **mark("swatch", index)))
        key.add(Element("text", entry, x=lx + 18, y=ly + index * 20 - 3, dominant_baseline="middle"))
    svg.add(key)
    return svg


def _sparkline(spec: ChartSpec, width: int, height: int, prefix: str) -> Element:
    series = spec.series[0]
    svg = root(width, height, spec.title or "Sparkline", describe(spec), prefix)
    present = series.finite
    if not present:
        return svg
    low, high = min(present), max(present)
    x = LinearScale((0, max(len(series.values) - 1, 1)), (3, width - 3))
    y = LinearScale((low, high) if high > low else (low - 1, high + 1), (height - 3, 3))
    points = [(x(i), y(v)) if v is not None else None for i, v in enumerate(series.values)]
    attrs = mark("line", 0, series.color)
    attrs["style"] = ";".join(filter(None, [attrs.get("style"), "stroke-width:1.5px"]))
    svg.add(Element("path", d=_line_path(points), **attrs))
    last_index = max(i for i, v in enumerate(series.values) if v is not None)
    last = points[last_index]
    assert last is not None
    show = _formatter(spec)
    svg.add(Element("circle", cx=last[0], cy=last[1], r=2.5, **mark("swatch", 0, series.color)).add(tooltip(f"last: {show(present[-1])}")))
    return svg


_BUILDERS = {
    "bar": _bar,
    "line": _line,
    "scatter": _scatter,
    "histogram": _histogram,
    "pie": _pie,
    "sparkline": _sparkline,
}


def chart_size(spec: ChartSpec, width: int | None = None, height: int | None = None) -> tuple[int, int]:
    """Pixel size: explicit arguments, then the spec, then per-kind defaults."""
    default = SPARKLINE_SIZE if spec.kind == "sparkline" else PIE_SIZE if spec.kind == "pie" else DEFAULT_SIZE
    return (width or spec.width or default[0], height or spec.height or default[1])


def render_svg(spec: ChartSpec, *, width: int | None = None, height: int | None = None, id_prefix: str | None = None) -> str:
    """Draw ``spec`` and return the SVG markup.

    ``id_prefix`` keeps element ids unique when several charts share an
    HTML page; by default it is derived from the spec's content.
    """
    if not isinstance(spec, ChartSpec):
        raise ConfigError(f"render_svg expects a ChartSpec, got {type(spec).__name__}")
    w, h = chart_size(spec, width, height)
    prefix = id_prefix or "pw-" + stable_hash(spec.to_dict(), 10)
    return _BUILDERS[spec.kind](spec, w, h, prefix).render()
