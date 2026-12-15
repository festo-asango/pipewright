"""GitHub-flavoured Markdown renderer.

Produces pipe tables with per-column alignment, fenced code blocks whose
fence is always longer than any backtick run in the code, nested headings,
GitHub alert callouts (``> [!WARNING]``) and an optional table of contents.
Cell values and plain text are escaped so data can never inject markup.
"""

from __future__ import annotations

import re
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
from .inline import parse_inline, render_spans, safe_href
from .numfmt import format_integer
from .textutil import Alignment

_ESCAPE_RE = re.compile(r"([\\`*_{}\[\]<>#|~])")
_LINE_START_RE = re.compile(r"^(\s*)(?:([-+=])|(\d+)([.)]))(\s|$)")
_GITHUB_ALERTS = {"info": "NOTE", "warning": "WARNING", "error": "CAUTION", "success": "TIP"}
_ALIGN_RULES = {Alignment.LEFT: ":---", Alignment.RIGHT: "---:", Alignment.CENTER: ":---:"}
CHART_MODES = ("ascii", "table", "none")


def escape_markdown(text: str) -> str:
    """Escape characters that Markdown would interpret, including list/heading markers at line starts."""
    escaped = _ESCAPE_RE.sub(r"\\\1", str(text))

    def marker(m: re.Match[str]) -> str:
        if m.group(2):
            return f"{m.group(1)}\\{m.group(2)}{m.group(5)}"
        return f"{m.group(1)}{m.group(3)}\\{m.group(4)}{m.group(5)}"

    return "\n".join(_LINE_START_RE.sub(marker, line) for line in escaped.split("\n"))


def escape_cell(text: str) -> str:
    """Escape a table cell: markup characters, pipes and line breaks (as ``<br>``)."""
    escaped = _ESCAPE_RE.sub(r"\\\1", str(text))
    return escaped.replace("\r\n", "\n").replace("\n", "<br>")


def code_fence(code: str, language: str = "") -> str:
    """Fenced code block whose fence cannot be closed by the code itself."""
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{code.rstrip(chr(10))}\n{fence}"


def _inline_code(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    padding = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{padding}{text}{padding}{fence}"


def _link_target(href: str) -> str:
    return href.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def inline_to_markdown(text: str) -> str:
    """Re-emit inline markup as Markdown with literal text escaped."""
    return render_spans(
        parse_inline(text),
        text=escape_markdown,
        code=_inline_code,
        em=lambda t: f"*{t}*",
        strong=lambda t: f"**{t}**",
        link=lambda label, href: f"[{label}]({_link_target(href)})" if safe_href(href) else label,
    )


def markdown_table(headers: list[str], rows: list[list[str]], aligns: list[Alignment]) -> str:
    """GitHub pipe table from formatted strings (cells are escaped here)."""
    if not headers:
        return ""
    head = "| " + " | ".join(escape_cell(h) or " " for h in headers) + " |"
    rule = "| " + " | ".join(_ALIGN_RULES[a] for a in aligns) + " |"
    body = ["| " + " | ".join(escape_cell(c) for c in row) + " |" for row in rows]
    return "\n".join([head, rule, *body])


@RENDERERS.register("markdown", aliases=("md", "gfm"))
class MarkdownRenderer(Renderer):
    """GitHub-flavoured Markdown output.

    Options: ``toc`` (table of contents after the title), ``github_alerts``
    (``> [!NOTE]`` callouts; otherwise bold-labelled quotes), ``charts``
    (``ascii`` draws text charts in code fences, ``table`` emits the chart
    data as a table, ``none`` omits them), ``chart_width``,
    ``explicit_anchors`` (emit ``<a id>`` tags before headings) and
    ``show_metadata``.
    """

    name = "markdown"
    extensions = (".md", ".markdown")
    media_type = "text/markdown"

    def __init__(
        self,
        toc: bool = False,
        github_alerts: bool = True,
        charts: str = "ascii",
        chart_width: int = 72,
        explicit_anchors: bool = False,
        show_metadata: bool = True,
    ) -> None:
        super().__init__()
        if charts not in CHART_MODES:
            raise ConfigError(f"unknown chart mode {charts!r}", details={"available": list(CHART_MODES)})
        self.toc = toc
        self.github_alerts = github_alerts
        self.charts = charts
        self.chart_width = chart_width
        self.explicit_anchors = explicit_anchors
        self.show_metadata = show_metadata

    def _heading(self, text: str, level: int, anchor: str = "") -> str:
        line = f"{'#' * level} {inline_to_markdown(text.replace(chr(10), ' '))}"
        if self.explicit_anchors and anchor:
            return f'<a id="{anchor}"></a>\n\n{line}'
        return line

    def render_title(self, report: Report) -> str:
        parts = [self._heading(report.title, 1)]
        if report.subtitle:
            parts.append(inline_to_markdown(report.subtitle))
        if self.show_metadata and report.metadata:
            parts.append("\n".join(f"- **{escape_markdown(str(k))}:** {escape_markdown(format_value(v))}" for k, v in report.metadata.items()))
        if self.toc:
            toc = self.table_of_contents(report)
            if toc:
                parts.append(toc)
        return "\n\n".join(parts)

    def table_of_contents(self, report: Report) -> str:
        """Nested bullet list linking to every section and heading."""
        entries = report.outline()
        if not entries:
            return ""
        base = min(e.level for e in entries)
        lines = ["**Contents**", ""]
        for entry in entries:
            indent = "  " * (entry.level - base)
            lines.append(f"{indent}- [{escape_markdown(entry.title)}](#{entry.anchor})")
        return "\n".join(lines)

    def section_heading(self, section: Section, depth: int) -> str:
        return self._heading(section.title, section_level(depth), self.anchor(section))

    def render_heading(self, block: Heading, depth: int) -> str:
        return self._heading(block.text, block.level, self.anchor(block))

    def render_paragraph(self, block: Paragraph, depth: int) -> str:
        return inline_to_markdown(block.text)

    def render_list(self, block: BulletList, depth: int) -> str:
        lines = []
        for number, item in enumerate(block.items, start=1):
            marker = f"{number}." if block.ordered else "-"
            body = inline_to_markdown(item).replace("\n", "\n" + " " * (len(marker) + 1))
            lines.append(f"{marker} {body}")
        return "\n".join(lines)

    def render_table(self, block: TableBlock, depth: int) -> str:
        visible = block.visible_table()
        formats = block.column_formats()
        columns = visible.columns
        parts = []
        if block.title:
            parts.append(f"**{inline_to_markdown(block.title)}**")
        if not columns:
            parts.append("*(no columns)*")
            return "\n\n".join(parts)
        aligns = [formats[c].align or Alignment.LEFT for c in columns]
        parts.append(markdown_table(header_labels(columns, formats), format_rows(visible.rows, columns, formats), aligns))
        notes = []
        if not visible.num_rows:
            notes.append("*(no rows)*")
        if block.hidden_rows:
            plural = "s" if block.hidden_rows != 1 else ""
            notes.append(
                f"*… {format_integer(block.hidden_rows)} more row{plural} "
                f"(showing {format_integer(visible.num_rows)} of {format_integer(block.table.num_rows)})*"
            )
        if block.caption:
            notes.append(inline_to_markdown(block.caption))
        parts.extend(notes)
        return "\n\n".join(parts)

    def render_key_value(self, block: KeyValue, depth: int) -> str:
        table = markdown_table(["Key", "Value"], [list(pair) for pair in block.formatted()], [Alignment.LEFT, Alignment.LEFT])
        return f"**{inline_to_markdown(block.title)}**\n\n{table}" if block.title else table

    def render_chart(self, block: Chart, depth: int) -> str:
        if self.charts == "none":
            return ""
        spec = block.spec
        if self.charts == "ascii":
            body = code_fence(render_ascii(spec, width=self.chart_width), "text")
        else:
            body = self._chart_table(spec)
            if spec.title:
                body = f"**{escape_markdown(spec.title)}**\n\n{body}"
        if block.caption:
            body += "\n\n" + inline_to_markdown(block.caption)
        return body

    def _chart_table(self, spec: Any) -> str:
        if spec.kind in ("scatter",) or (spec.kind == "line" and not spec.categories):
            headers = ["series", "x", "y"]
            rows = [[s.name, format_value(x), format_value(y)] for s in spec.series for x, y in s.points()]
            return markdown_table(headers, rows, [Alignment.LEFT, Alignment.RIGHT, Alignment.RIGHT])
        if spec.kind in ("histogram", "sparkline"):
            values = spec.series[0].values
            return markdown_table(["#", "value"], [[str(i + 1), format_value(v)] for i, v in enumerate(values)], [Alignment.RIGHT, Alignment.RIGHT])
        headers = [spec.x_label or "category"] + [s.name for s in spec.series]
        rows = [[category] + [format_value(s.values[i]) for s in spec.series] for i, category in enumerate(spec.categories)]
        return markdown_table(headers, rows, [Alignment.LEFT] + [Alignment.RIGHT] * len(spec.series))

    def render_code(self, block: CodeBlock, depth: int) -> str:
        fence = code_fence(block.code, block.language)
        return f"**{inline_to_markdown(block.title)}**\n\n{fence}" if block.title else fence

    def render_callout(self, block: Callout, depth: int) -> str:
        body = inline_to_markdown(block.text).split("\n")
        if self.github_alerts:
            lines = [f"> [!{_GITHUB_ALERTS[block.level]}]"]
            if block.title:
                lines.append(f"> **{inline_to_markdown(block.title)}**")
                lines.append(">")
        else:
            lines = [f"> **{inline_to_markdown(block.label)}**", ">"]
        lines.extend(f"> {line}".rstrip() for line in body)
        return "\n".join(lines)

    def render_divider(self, block: Divider, depth: int) -> str:
        return "---"
