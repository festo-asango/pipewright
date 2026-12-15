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
