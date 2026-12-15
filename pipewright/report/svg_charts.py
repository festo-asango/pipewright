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
