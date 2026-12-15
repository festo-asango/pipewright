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


def fmt(value: float) -> str:
    """Compact coordinate: at most two decimals, no trailing zeros."""
    if not math.isfinite(value):
        raise ConfigError(f"non-finite SVG coordinate {value!r}")
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


class Element:
    """An SVG element with attributes, child elements and optional text."""

    __slots__ = ("tag", "attrs", "children", "text")

    def __init__(self, tag: str, text: str | None = None, **attrs: Any) -> None:
        self.tag = tag
        self.text = text
        self.children: list[Element] = []
        self.attrs: dict[str, Any] = {}
        for key, value in attrs.items():
            self.attrs[key.rstrip("_").replace("_", "-")] = value

    def add(self, *children: "Element | None") -> "Element":
        """Append children (``None`` entries are skipped); returns ``self``."""
        self.children.extend(c for c in children if c is not None)
        return self

    def extend(self, children: Iterable["Element"]) -> "Element":
        self.children.extend(children)
        return self

    def render(self) -> str:
        parts = [f"<{self.tag}"]
        for key, value in self.attrs.items():
            if value is None or value is False:
                continue
            if isinstance(value, float):
                value = fmt(value)
            parts.append(f' {key}="{html.escape(str(value), quote=True)}"')
        if not self.children and self.text is None:
            return "".join(parts) + "/>"
        inner = html.escape(self.text, quote=False) if self.text is not None else ""
        inner += "".join(child.render() for child in self.children)
        return "".join(parts) + f">{inner}</{self.tag}>"


def estimate_width(text: str, size: float = 12.0) -> float:
    """Rough rendered width of ``text`` in pixels for a proportional sans font."""
    narrow = sum(1 for ch in text if ch in "il.,:;'|!1 ")
    wide = sum(1 for ch in text if ch in "mwMW@%")
    return size * (0.58 * (len(text) - narrow - wide) + 0.3 * narrow + 0.85 * wide)


def series_class(index: int) -> str:
    if index >= MAX_SERIES:
        raise ConfigError(f"charts support at most {MAX_SERIES} series; fold the rest into an 'Other' series")
    return f"pw-s{index}"


def mark(kind: str, index: int, explicit: str | None = None) -> dict[str, Any]:
    """Class (and inline colour) attributes for a mark of series ``index``.

    ``kind`` is ``bar``, ``line``, ``dot``, ``slice`` or ``swatch``.  An
    explicit colour overrides the palette through the ``--c`` property.
    """
    if explicit:
        return {"class_": f"pw-{kind}", "style": f"--c:{explicit}"}
    return {"class_": f"pw-{kind} {series_class(index)}"}


def tooltip(text: str) -> Element:
    """A ``<title>`` child, shown by browsers as a hover tooltip."""
    return Element("title", text)


@dataclasses.dataclass
class Frame:
    """The plotting rectangle inside the chart margins."""

    left: float
    top: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.left + self.width

    @property
    def bottom(self) -> float:
        return self.top + self.height


def root(width: int, height: int, title: str, description: str, id_prefix: str) -> Element:
    """The ``<svg>`` element with styles, background, ``<title>`` and ``<desc>``."""
    svg = Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        viewBox=f"0 0 {width} {height}",
        width=width,
        height=height,
        role="img",
        class_="pw-chart",
        aria_labelledby=f"{id_prefix}-title {id_prefix}-desc",
    )
    svg.add(Element("title", title or "Chart", id=f"{id_prefix}-title"))
    svg.add(Element("desc", description, id=f"{id_prefix}-desc"))
    svg.add(Element("style", stylesheet()))
    svg.add(Element("rect", class_="pw-bg", x=0, y=0, width=width, height=height))
    return svg


def value_axis(
    scale: LinearScale, ticks: Ticks, frame: Frame, *, orient: str = "left", grid: bool = True, labels: Sequence[str] | None = None
) -> Element:
    """Numeric axis with tick labels and recessive grid lines.

    ``orient`` is ``left`` (vertical axis) or ``bottom`` (horizontal axis).
    """
    group = Element("g", class_="pw-value-axis")
    texts = list(labels) if labels is not None else ticks.labels(compact=True)
    for value, label in zip(ticks.values, texts):
        position = scale(value)
        if orient == "left":
            if grid:
                group.add(Element("line", class_="pw-grid", x1=frame.left, x2=frame.right, y1=position, y2=position))
            group.add(Element("text", label, x=frame.left - 8, y=position, text_anchor="end", dominant_baseline="middle"))
        else:
            if grid:
                group.add(Element("line", class_="pw-grid", x1=position, x2=position, y1=frame.top, y2=frame.bottom))
            group.add(Element("text", label, x=position, y=frame.bottom + 16, text_anchor="middle"))
    return group


def category_axis(band: BandScale, frame: Frame, *, orient: str = "bottom") -> tuple[Element, float]:
    """Category labels for a band scale; returns the group and the extra space used.

    Bottom labels that would collide are truncated and rotated by -40
    degrees; left labels are truncated to the margin width.
    """
    group = Element("g", class_="pw-category-axis")
    labels = [str(c) for c in band.categories]
    if orient == "left":
        for label in labels:
            y = band.center(label)
            group.add(Element("text", truncate(label, 24), x=frame.left - 8, y=y, text_anchor="end", dominant_baseline="middle"))
        return group, 0.0
    widest = max((estimate_width(label) for label in labels), default=0.0)
    rotate = widest > band.step * 0.95
    extra = 0.0
    for label in labels:
        x = band.center(label)
        if rotate:
            short = truncate(label, 18)
            extra = max(extra, estimate_width(short) * 0.64)
            y = frame.bottom + 12
            group.add(Element("text", short, x=x, y=y, text_anchor="end", transform=f"rotate(-40 {fmt(x)} {fmt(y)})"))
        else:
            group.add(Element("text", label, x=x, y=frame.bottom + 16, text_anchor="middle"))
    return group, extra


def axis_line(frame: Frame, position: float, *, vertical: bool = False) -> Element:
    """Baseline (horizontal, at ``y=position``) or vertical axis line (at ``x=position``)."""
    if vertical:
        return Element("line", class_="pw-axis", x1=position, x2=position, y1=frame.top, y2=frame.bottom)
    return Element("line", class_="pw-axis", x1=frame.left, x2=frame.right, y1=position, y2=position)


def axis_titles(frame: Frame, x_label: str, y_label: str, *, height: int, x_offset: float = 0.0) -> list[Element]:
    """Axis titles: x centred below the plot, y rotated along the left edge."""
    out = []
    if x_label:
        out.append(Element("text", x_label, x=frame.left + frame.width / 2, y=height - 8 - x_offset, text_anchor="middle"))
    if y_label:
        y = frame.top + frame.height / 2
        out.append(Element("text", y_label, x=14, y=y, text_anchor="middle", transform=f"rotate(-90 14 {fmt(y)})"))
    return out


def legend_height(names: Sequence[str], width: float) -> float:
    """Vertical space a legend for ``names`` needs when wrapped to ``width``."""
    rows, used = 1, 0.0
    for name in names:
        item = 18 + estimate_width(name) + 16
        if used and used + item > width:
            rows, used = rows + 1, 0.0
        used += item
    return rows * 18.0


def legend(names: Sequence[str], colours: Sequence[str | None], x: float, y: float, width: float) -> Element:
    """Horizontal legend of swatches and names, wrapping to ``width``."""
    group = Element("g", class_="pw-legend")
    cx, cy = x, y
    for index, (name, colour) in enumerate(zip(names, colours)):
        item = 18 + estimate_width(name) + 16
        if cx > x and cx + item > x + width:
            cx, cy = x, cy + 18
        group.add(Element("rect", x=cx, y=cy - 9, width=12, height=12, rx=2, **mark("swatch", index, colour)))
        group.add(Element("text", name, x=cx + 18, y=cy - 3, dominant_baseline="middle"))
        cx += item
    return group


def rounded_bar(x: float, y: float, width: float, height: float, *, radius: float = 4.0, end: str = "top") -> str:
    """Path data for a bar with rounded corners only at its data end.

    ``end`` is ``top``, ``bottom``, ``right`` or ``left`` - the side away
    from the baseline.
    """
    if width <= 0 or height <= 0:
        return f"M{fmt(x)},{fmt(y)}"
    r = min(radius, width / 2, height / 2)
    x2, y2 = x + width, y + height
    f = fmt
    if end == "top":
        return f"M{f(x)},{f(y2)}V{f(y + r)}Q{f(x)},{f(y)} {f(x + r)},{f(y)}H{f(x2 - r)}Q{f(x2)},{f(y)} {f(x2)},{f(y + r)}V{f(y2)}Z"
    if end == "bottom":
        return f"M{f(x)},{f(y)}V{f(y2 - r)}Q{f(x)},{f(y2)} {f(x + r)},{f(y2)}H{f(x2 - r)}Q{f(x2)},{f(y2)} {f(x2)},{f(y2 - r)}V{f(y)}Z"
    if end == "right":
        return f"M{f(x)},{f(y)}H{f(x2 - r)}Q{f(x2)},{f(y)} {f(x2)},{f(y + r)}V{f(y2 - r)}Q{f(x2)},{f(y2)} {f(x2 - r)},{f(y2)}H{f(x)}Z"
    if end == "left":
        return f"M{f(x2)},{f(y)}H{f(x + r)}Q{f(x)},{f(y)} {f(x)},{f(y + r)}V{f(y2 - r)}Q{f(x)},{f(y2)} {f(x + r)},{f(y2)}H{f(x2)}Z"
    raise ConfigError(f"unknown bar end {end!r}")
