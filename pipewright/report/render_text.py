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
