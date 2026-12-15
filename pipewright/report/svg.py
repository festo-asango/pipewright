"""SVG primitives shared by the chart functions.

This module provides a tiny element tree that serialises to compact,
well-escaped SVG, the colour palette (light and dark variants switched with
``prefers-color-scheme``), text measurement estimates and the drawing of
axes, grid lines and legends.
"""

from __future__ import annotations

import dataclasses
import html
import math
from typing import Any, Iterable, Sequence

from ..core.errors import ConfigError
from .scales import BandScale, LinearScale, Ticks
from .textutil import truncate

#: Categorical series colours (light surface, dark surface), in fixed order.
PALETTE: tuple[tuple[str, str], ...] = (
    ("#257de0", "#338ced"),
    ("#f47230", "#e76624"),
    ("#00b894", "#00a888"),
    ("#f2a600", "#d28e05"),
    ("#ee7fac", "#e24d8b"),
    ("#008a17", "#0aac23"),
    ("#6a4ce2", "#9887ef"),
    ("#ec4647", "#eb6263"),
)
MAX_SERIES = len(PALETTE)

#: Chart chrome per mode: surface, primary ink, secondary ink, grid line, axis line.
CHROME = {
    "light": {"surface": "#ffffff", "ink": "#191919", "muted": "#666666", "grid": "#e7e7e7", "axis": "#c2c2c2"},
    "dark": {"surface": "#191919", "ink": "#efefef", "muted": "#9c9c9c", "grid": "#303030", "axis": "#474747"},
}

FONT_FAMILY = 'system-ui, -apple-system, "Segoe UI", sans-serif'


def _variables(mode: str) -> str:
    chrome = CHROME[mode]
    index = 0 if mode == "light" else 1
    parts = [f"--pw-{name}:{value}" for name, value in chrome.items()]
    parts.extend(f"--pw-s{i}:{colours[index]}" for i, colours in enumerate(PALETTE))
    return ";".join(parts)


def stylesheet(scope: str = ".pw-chart") -> str:
    """CSS for chart elements under ``scope``, with a dark variant.

    Each mark reads its colour from the ``--c`` custom property, which the
    ``pw-s<N>`` series classes (or an inline ``style``) set.
    """
    series = "".join(f"{scope} .pw-s{i}{{--c:var(--pw-s{i})}}" for i in range(MAX_SERIES))
    return (
        f"{scope}{{{_variables('light')};font-family:{FONT_FAMILY};font-size:12px}}"
        f"@media (prefers-color-scheme: dark){{{scope}{{{_variables('dark')}}}}}"
        f"{scope} .pw-bg{{fill:var(--pw-surface)}}"
        f"{scope} text{{fill:var(--pw-muted);font-variant-numeric:tabular-nums}}"
        f"{scope} .pw-title{{fill:var(--pw-ink);font-size:14px;font-weight:600}}"
        f"{scope} .pw-value{{fill:var(--pw-ink);font-size:11px}}"
        f"{scope} .pw-grid{{stroke:var(--pw-grid);stroke-width:1}}"
        f"{scope} .pw-axis{{stroke:var(--pw-axis);stroke-width:1}}"
        f"{scope} .pw-line{{fill:none;stroke:var(--c);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}}"
        f"{scope} .pw-bar,{scope} .pw-swatch{{fill:var(--c)}}"
        f"{scope} .pw-bar{{stroke:var(--pw-surface);stroke-width:1}}"
        f"{scope} .pw-dot{{fill:var(--c);stroke:var(--pw-surface);stroke-width:2}}"
        f"{scope} .pw-slice{{fill:var(--c);stroke:var(--pw-surface);stroke-width:2}}"
        f"{scope} .pw-bar:hover,{scope} .pw-dot:hover,{scope} .pw-slice:hover{{opacity:.8}}"
        + series
    )
