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
