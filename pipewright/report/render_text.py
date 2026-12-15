"""Plain-text renderer for terminals, logs and e-mail.

Tables are drawn with box-drawing characters (or ASCII), columns are
shrunk to fit the page width with truncation or wrapping, headings are
underlined and charts are drawn with :mod:`~pipewright.report.ascii_charts`.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from ..core.errors import ConfigError
from ..core.registry import RENDERERS
from .ascii_charts import render_ascii
from .base import Renderer
from .colfmt import format_rows, format_value, header_labels
from .document import (
    BulletList,
    Callout,
    Chart,
    CodeBlock,
    Divider,
    Heading,
    KeyValue,
    Paragraph,
    Report,
    Section,
    TableBlock,
    section_level,
)
from .inline import parse_inline, render_spans
from .numfmt import format_integer
from .textutil import Alignment, clean, display_width, fit_widths, indent, pad, truncate, underline, wrap


@dataclasses.dataclass(frozen=True)
class BoxStyle:
    """Characters for one table border style.

    Each rule is ``(left, horizontal, junction, right)``; ``vertical`` is
    ``(left, inner, right)``.  Empty strings omit a border.
    """

    top: tuple[str, str, str, str]
    header: tuple[str, str, str, str]
    bottom: tuple[str, str, str, str]
    vertical: tuple[str, str, str]
    row: tuple[str, str, str, str] | None = None


BOX_STYLES: dict[str, BoxStyle] = {
    "unicode": BoxStyle(("┌", "─", "┬", "┐"), ("├", "─", "┼", "┤"), ("└", "─", "┴", "┘"), ("│", "│", "│"), ("├", "─", "┼", "┤")),
    "rounded": BoxStyle(("╭", "─", "┬", "╮"), ("├", "─", "┼", "┤"), ("╰", "─", "┴", "╯"), ("│", "│", "│"), ("├", "─", "┼", "┤")),
    "heavy": BoxStyle(("┏", "━", "┳", "┓"), ("┣", "━", "╋", "┫"), ("┗", "━", "┻", "┛"), ("┃", "┃", "┃"), ("┣", "━", "╋", "┫")),
    "double": BoxStyle(("╔", "═", "╦", "╗"), ("╠", "═", "╬", "╣"), ("╚", "═", "╩", "╝"), ("║", "║", "║"), ("╟", "─", "╫", "╢")),
    "ascii": BoxStyle(("+", "-", "+", "+"), ("+", "=", "+", "+"), ("+", "-", "+", "+"), ("|", "|", "|"), ("+", "-", "+", "+")),
    "compact": BoxStyle(("", "", "", ""), ("", "─", " ", ""), ("", "", "", ""), ("", " ", "")),
    "compact-ascii": BoxStyle(("", "", "", ""), ("", "-", " ", ""), ("", "", "", ""), ("", " ", "")),
}

_CALLOUT_ICONS = {
    True: {"info": "ℹ", "warning": "⚠", "error": "✖", "success": "✔"},
    False: {"info": "[i]", "warning": "[!]", "error": "[x]", "success": "[ok]"},
}
_UNDERLINES = {1: "=", 2: "-", 3: "~"}


def inline_to_text(text: str) -> str:
    """Inline markup as plain text: emphasis dropped, code kept in backticks, links as ``label (url)``."""
    return render_spans(
        parse_inline(text),
        text=lambda t: t,
        code=lambda t: f"`{t}`",
        em=lambda t: t,
        strong=lambda t: t,
        link=lambda label, href: label if not href or label == href else f"{label} ({href})",
    )


def render_grid(
    headers: list[str],
    rows: list[list[str]],
    aligns: list[Alignment],
    *,
    width: int = 100,
    style: str = "unicode",
    max_cell_width: int | None = 40,
    column_limits: list[int | None] | None = None,
    wrap_cells: bool = False,
    row_lines: bool = False,
) -> str:
    """Draw a table of already formatted strings.

    Column widths start at their content width (capped by ``max_cell_width``
    or the per-column ``column_limits``) and are shrunk with
    :func:`~pipewright.report.textutil.fit_widths` until the table fits in
    ``width`` cells.  Overlong cells are truncated with an ellipsis, or
    wrapped onto several lines when ``wrap_cells`` is true.
    """
    try:
        box = BOX_STYLES[style]
    except KeyError:
        raise ConfigError(f"unknown table style {style!r}", details={"available": sorted(BOX_STYLES)}) from None
    count = len(headers)
    if any(len(r) != count for r in rows):
        raise ConfigError("every table row needs one cell per header")
    if count == 0:
        return "(no columns)"
    headers = [clean(h) for h in headers]
    rows = [[clean(c, newlines="\n" if wrap_cells else " ") for c in row] for row in rows]
    limits = column_limits or [None] * count
    natural = []
    for index in range(count):
        column_cells = [headers[index]] + [r[index] for r in rows]
        size = max(display_width(line) for cell in column_cells for line in cell.split("\n"))
        cap = limits[index] or max_cell_width
        natural.append(max(1, min(size, cap) if cap else size))
    pad_cells = 0 if style.startswith("compact") else 2
    chrome = sum(display_width(v) for v in box.vertical[::2]) + display_width(box.vertical[1]) * (count - 1) + pad_cells * count
    minimum = [min(max(display_width(h), 3), 8) for h in headers]
    widths = fit_widths(natural, max(count, width - chrome), minimum)

    def cell_lines(text: str, column: int) -> list[str]:
        size = widths[column]
        if wrap_cells:
            return wrap(text, size) or [""]
        return [truncate(text, size)]

    def rule(parts: tuple[str, str, str, str]) -> str | None:
        left, fill, joint, right = parts
        if not fill:
            return None
        spans = [fill * (w + pad_cells) for w in widths]
        return (left + joint.join(spans) + right).rstrip()

    def line(cells: list[list[str]], line_index: int) -> str:
        left, inner, right = box.vertical
        space = " " if pad_cells else ""
        texts = []
        for column, lines in enumerate(cells):
            text = lines[line_index] if line_index < len(lines) else ""
            texts.append(f"{space}{pad(text, widths[column], aligns[column])}{space}")
        return (left + inner.join(texts) + right).rstrip()

    out = []
    top = rule(box.top)
    if top:
        out.append(top)
    header_cells = [cell_lines(h, i) for i, h in enumerate(headers)]
    out.extend(line(header_cells, k) for k in range(max(len(c) for c in header_cells)))
    separator = rule(box.header)
    if separator:
        out.append(separator)
    for number, row in enumerate(rows):
        if row_lines and number and box.row:
            between = rule(box.row)
            if between:
                out.append(between)
        cells = [cell_lines(text, i) for i, text in enumerate(row)]
        out.extend(line(cells, k) for k in range(max(len(c) for c in cells)))
    bottom = rule(box.bottom)
    if bottom:
        out.append(bottom)
    return "\n".join(out)


@RENDERERS.register("text", aliases=("txt", "plain"))
class TextRenderer(Renderer):
    """Monospace plain-text output.

    Options: ``width`` (page width in cells), ``unicode`` (box drawing and
    block characters, else pure ASCII), ``table_style`` (one of
    :data:`BOX_STYLES`), ``max_cell_width``, ``wrap_cells``, ``row_lines``,
    ``number_sections`` (``1.2 Title``), ``chart_height`` and
    ``show_metadata``.
    """

    name = "text"
    extensions = (".txt", ".text", ".log")
    media_type = "text/plain"

    def __init__(
        self,
        width: int = 100,
        unicode: bool = True,
        table_style: str | None = None,
        max_cell_width: int = 40,
        wrap_cells: bool = False,
        row_lines: bool = False,
        number_sections: bool = False,
        chart_height: int = 12,
        show_metadata: bool = True,
    ) -> None:
        super().__init__()
        if width < 20:
            raise ConfigError("text width must be at least 20", details={"width": width})
        style = table_style or ("unicode" if unicode else "ascii")
        if style not in BOX_STYLES:
            raise ConfigError(f"unknown table style {style!r}", details={"available": sorted(BOX_STYLES)})
        self.width = width
        self.unicode = unicode
        self.table_style = style
        self.max_cell_width = max_cell_width
        self.wrap_cells = wrap_cells
        self.row_lines = row_lines
        self.number_sections = number_sections
        self.chart_height = chart_height
        self.show_metadata = show_metadata
        self._counters: list[int] = []

    def render(self, report: Report) -> str:
        self._counters = []
        return super().render(report)

    def _heading(self, text: str, level: int) -> str:
        text = clean(text)
        char = _UNDERLINES.get(level)
        if char is None:
            return f"{'▸' if self.unicode else '>'} {text}"
        return f"{text}\n{underline(text, char)}"

    def render_title(self, report: Report) -> str:
        parts = [self._heading(report.title, 1)]
        if report.subtitle:
            parts.append("\n".join(wrap(inline_to_text(report.subtitle), self.width)))
        if self.show_metadata and report.metadata:
            parts.append(self._pairs([(str(k), format_value(v)) for k, v in report.metadata.items()]))
        return "\n\n".join(parts)

    def _number(self, depth: int) -> str:
        del self._counters[depth + 1 :]
        while len(self._counters) <= depth:
            self._counters.append(0)
        self._counters[depth] += 1
        return ".".join(str(n) for n in self._counters[: depth + 1])

    def section_heading(self, section: Section, depth: int) -> str:
        title = section.title
        if self.number_sections:
            title = f"{self._number(depth)} {title}"
        return self._heading(title, section_level(depth))

    def render_heading(self, block: Heading, depth: int) -> str:
        return self._heading(block.text, block.level)

    def render_paragraph(self, block: Paragraph, depth: int) -> str:
        return "\n".join(wrap(inline_to_text(block.text), self.width))

    def render_list(self, block: BulletList, depth: int) -> str:
        lines = []
        bullet = "•" if self.unicode else "-"
        marker_width = len(f"{len(block.items)}.") if block.ordered else 1
        for number, item in enumerate(block.items, start=1):
            marker = f"{number}.".rjust(marker_width) if block.ordered else bullet
            hang = " " * (display_width(marker) + 1)
            lines.extend(wrap(inline_to_text(item), self.width, initial_indent=marker + " ", subsequent_indent=hang))
        return "\n".join(lines)

    def render_table(self, block: TableBlock, depth: int) -> str:
        visible = block.visible_table()
        formats = block.column_formats()
        columns = visible.columns
        headers = header_labels(columns, formats)
        rows = format_rows(visible.rows, columns, formats)
        aligns = [formats[c].align or Alignment.LEFT for c in columns]
        parts = []
        if block.title:
            parts.append(clean(block.title))
        if not columns:
            parts.append("(no columns)")
            return "\n".join(parts)
        grid = render_grid(
            headers,
            rows,
            aligns,
            width=self.width,
            style=self.table_style,
            max_cell_width=self.max_cell_width,
            column_limits=[formats[c].max_width for c in columns],
            wrap_cells=self.wrap_cells,
            row_lines=self.row_lines,
        )
        parts.append(grid)
        if not rows:
            parts.append("(no rows)")
        if block.hidden_rows:
            ellipsis = "…" if self.unicode else "..."
            parts.append(
                f"{ellipsis} {format_integer(block.hidden_rows)} more row{'s' if block.hidden_rows != 1 else ''} "
                f"(showing {format_integer(visible.num_rows)} of {format_integer(block.table.num_rows)})"
            )
        if block.caption:
            parts.append("\n".join(wrap(inline_to_text(block.caption), self.width)))
        return "\n".join(parts)

    def _pairs(self, items: list[tuple[str, str]]) -> str:
        if not items:
            return ""
        key_width = min(max(display_width(k) for k, _ in items), max(8, self.width // 3))
        value_width = max(10, self.width - key_width - 2)
        lines = []
        for key, value in items:
            label = pad(truncate(clean(key), key_width), key_width)
            wrapped = wrap(value, value_width) or [""]
            lines.append(f"{label}  {wrapped[0]}".rstrip())
            lines.extend(f"{' ' * key_width}  {extra}".rstrip() for extra in wrapped[1:])
        return "\n".join(lines)

    def render_key_value(self, block: KeyValue, depth: int) -> str:
        body = self._pairs([(k, v) for k, v in block.formatted()])
        return f"{clean(block.title)}\n{body}" if block.title else body

    def render_chart(self, block: Chart, depth: int) -> str:
        chart = render_ascii(block.spec, width=min(self.width, 100), height=self.chart_height, unicode=self.unicode)
        if block.caption:
            chart += "\n" + "\n".join(wrap(inline_to_text(block.caption), self.width))
        return chart

    def render_code(self, block: CodeBlock, depth: int) -> str:
        body = indent(block.code.expandtabs(4).rstrip("\n"), "    ")
        return f"{clean(block.title)}:\n{body}" if block.title else body

    def render_callout(self, block: Callout, depth: int) -> str:
        icon = _CALLOUT_ICONS[self.unicode][block.level]
        bar = "│ " if self.unicode else "| "
        heading = f"{icon} {block.label}"
        body = wrap(inline_to_text(block.text), self.width - display_width(bar))
        return "\n".join([f"{bar}{heading}"] + [f"{bar}{line}".rstrip() for line in body])

    def render_divider(self, block: Divider, depth: int) -> str:
        return ("─" if self.unicode else "-") * self.width


def table_to_text(table: Any, **options: Any) -> str:
    """Render a single core table as a text grid (``max_rows``, ``formats``... as for :class:`TableBlock`)."""
    renderer_options = {k: options.pop(k) for k in list(options) if k in ("width", "unicode", "table_style", "max_cell_width", "wrap_cells", "row_lines")}
    renderer = TextRenderer(**renderer_options)
    return renderer.render_table(TableBlock(table, **options), 0)
