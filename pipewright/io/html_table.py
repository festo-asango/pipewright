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


@dataclasses.dataclass
class HtmlTable:
    """A parsed table: a grid of cell texts plus metadata."""

    rows: list[list[str]]
    header_rows: int
    caption: str
    attrs: dict[str, str]
    index: int

    def text(self) -> str:
        """All cell text, for matching tables by content."""
        return " ".join(cell for row in self.rows for cell in row)


@dataclasses.dataclass
class _Building:
    index: int
    attrs: dict[str, str]
    rows: list[list[_Cell]] = dataclasses.field(default_factory=list)
    header_flags: list[bool] = dataclasses.field(default_factory=list)
    caption: list[str] = dataclasses.field(default_factory=list)
    section: str = "tbody"
    cell: _Cell | None = None
    in_caption: bool = False


def _span(value: str | None) -> int:
    try:
        return max(1, min(int(value or 1), _MAX_SPAN))
    except ValueError:
        return 1


def _clean(parts: list[str]) -> str:
    joined = "".join(parts)
    lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in joined.split("\n")]
    return "\n".join(line for line in lines if line) if len(lines) > 1 else lines[0]


class TableParser(HTMLParser):
    """Collect every ``<table>`` of a document (nested ones included)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[HtmlTable] = []
        self._stack: list[_Building] = []
        self._count = 0

    # -- helpers ---------------------------------------------------------------

    def _close_cell(self, table: _Building) -> None:
        if table.cell is not None:
            if not table.rows:
                self._new_row(table)
            table.rows[-1].append(table.cell)
            table.cell = None

    def _new_row(self, table: _Building) -> None:
        table.rows.append([])
        table.header_flags.append(table.section == "thead")

    # -- HTMLParser hooks --------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        if tag == "table":
            self._stack.append(_Building(self._count, attributes))
            self._count += 1
            return
        if not self._stack:
            return
        table = self._stack[-1]
        if tag in _SECTION_TAGS:
            self._close_cell(table)
            table.section = tag
        elif tag == "tr":
            self._close_cell(table)
            self._new_row(table)
        elif tag in _CELL_TAGS:
            self._close_cell(table)
            table.cell = _Cell([], tag == "th", _span(attributes.get("colspan")), _span(attributes.get("rowspan")))
        elif tag == "br" and table.cell is not None:
            table.cell.text.append("\n")
        elif tag == "caption":
            table.in_caption = True

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if not self._stack:
            return
        table = self._stack[-1]
        if tag == "table":
            self._close_cell(table)
            self._stack.pop()
            self.tables.append(_finish(table))
            # A nested table's text also belongs to the enclosing cell.
            if self._stack and self._stack[-1].cell is not None:
                self._stack[-1].cell.text.append(" ")
        elif tag in _CELL_TAGS:
            self._close_cell(table)
        elif tag == "tr":
            self._close_cell(table)
        elif tag in _SECTION_TAGS:
            self._close_cell(table)
            table.section = "tbody"
        elif tag == "caption":
            table.in_caption = False

    def handle_data(self, data: str) -> None:
        if not self._stack:
            return
        table = self._stack[-1]
        if table.in_caption:
            table.caption.append(data)
        elif table.cell is not None:
            table.cell.text.append(data)
        for outer in self._stack[:-1]:
            if outer.cell is not None:
                outer.cell.text.append(data)

    def close(self) -> None:
        super().close()
        while self._stack:
            table = self._stack.pop()
            self._close_cell(table)
            self.tables.append(_finish(table))
        self.tables.sort(key=lambda t: t.index)


def _finish(table: _Building) -> HtmlTable:
    """Expand spans into a rectangular grid of strings."""
    grid: dict[tuple[int, int], str] = {}
    header_rows = 0
    counted_header = True
    for row_index, (cells, in_thead) in enumerate(zip(table.rows, table.header_flags)):
        column = 0
        for cell in cells:
            while (row_index, column) in grid:
                column += 1
            text = _clean(cell.text)
            for dr in range(cell.rowspan):
                for dc in range(cell.colspan):
                    grid[(row_index + dr, column + dc)] = text
            column += cell.colspan
        all_header = bool(cells) and all(cell.header for cell in cells)
        if counted_header and (in_thead or all_header):
            header_rows += 1
        else:
            counted_header = False
    height = max((r for r, _ in grid), default=-1) + 1
    width = max((c for _, c in grid), default=-1) + 1
    rows = [[grid.get((r, c), "") for c in range(width)] for r in range(height)]
    return HtmlTable(rows, header_rows, _clean(table.caption) if table.caption else "", table.attrs, table.index)


def parse_tables(markup: str) -> list[HtmlTable]:
    """All tables in ``markup`` in document order."""
    parser = TableParser()
    parser.feed(markup)
    parser.close()
    return parser.tables
