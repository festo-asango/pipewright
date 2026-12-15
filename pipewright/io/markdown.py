"""Markdown (GitHub-flavoured) pipe tables.

The source finds tables in a Markdown document (a header row followed by a
``---`` separator row), optionally the first one after a given heading, and
reads its cells as strings that are then typed like CSV values.  The sink
renders aligned, escaped tables, optionally under a heading.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO

from ..core.errors import ConfigError, ConnectorError
from ..core.registry import SINKS, SOURCES
from ..core.table import Table
from .base import FileSink, FileSource, check_choice, check_non_negative
from .values import NullValues, TextFormat, coerce_rows, infer_text_schema, string_schema, unique_names

_SEPARATOR_CELL_RE = re.compile(r"^:?-{1,}:?$")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_BREAK_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_MARKUP_RES = (
    (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"__(.+?)__"), r"\1"),
    (re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])"), r"\1"),
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
)
_ALIGNMENTS = ("left", "right", "center", None)


@dataclasses.dataclass
class MarkdownTable:
    """A table found in a Markdown document."""

    header: list[str]
    alignments: list[str | None]
    rows: list[list[str]]
    line: int
    heading: str | None = None


def split_cells(line: str) -> list[str]:
    """Split a table row on unescaped pipes, dropping the optional outer pipes."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells: list[str] = []
    current: list[str] = []
    in_code = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text) and text[index + 1] == "|":
            current.append("|")
            index += 2
            continue
        if char == "`":
            in_code = not in_code
        if char == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells
