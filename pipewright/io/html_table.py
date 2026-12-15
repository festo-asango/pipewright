"""HTML tables, parsed with :mod:`html.parser` and written as escaped markup.

The parser copes with the HTML found in the wild: omitted ``</td>`` and
``</tr>`` tags, nested tables, ``colspan``/``rowspan`` (cells are repeated
over the area they span), ``<br>`` line breaks and character references.
"""

from __future__ import annotations

import dataclasses
import html
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Sequence, TextIO

from ..core.errors import ConfigError, ConnectorError
from ..core.registry import SINKS, SOURCES
from ..core.table import Table
from .base import FileSink, FileSource, check_choice, check_non_negative
from .values import NullValues, TextFormat, coerce_rows, infer_text_schema, string_schema, unique_names

_WHITESPACE_RE = re.compile(r"[ \t\r\n\f]+")
_CELL_TAGS = ("td", "th")
_SECTION_TAGS = ("thead", "tbody", "tfoot")
_MAX_SPAN = 1000


@dataclasses.dataclass
class _Cell:
    text: list[str]
    header: bool
    colspan: int
    rowspan: int
