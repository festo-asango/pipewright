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
