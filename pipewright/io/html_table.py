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


@SOURCES.register(aliases=("htm", "html_table"))
class HtmlTableSource(FileSource):
    """Read a table from an HTML document.

    Choose the table with ``table_id`` (its ``id`` attribute), ``match``
    (text that must appear in its caption or cells) and ``table_index``
    among the remaining candidates.  ``header`` is ``auto`` (``<thead>`` or
    leading rows of ``<th>`` cells), ``True`` (first row) or ``False``.
    """

    name = "html"

    def __init__(
        self,
        path: Any,
        *,
        table_index: int = 0,
        table_id: str | None = None,
        match: str | None = None,
        header: bool | str = "auto",
        infer_types: bool = True,
        null_values: Sequence[str] | str | None = ("",),
        on_type_error: str = "raise",
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.table_index = check_non_negative("table_index", table_index, allow_none=False) or 0
        self.table_id = table_id
        self.match = match
        if isinstance(header, str) and header != "auto":
            raise ConfigError(f"header must be true, false or 'auto', got {header!r}")
        self.header = header
        self.infer_types = bool(infer_types)
        self.null_values = NullValues(null_values)
        self.on_type_error = check_choice("on_type_error", on_type_error, ("raise", "null"))

    def select(self, tables: list[HtmlTable], label: str) -> HtmlTable:
        """Apply the table selection options."""
        candidates = tables
        if self.table_id is not None:
            candidates = [t for t in candidates if t.attrs.get("id") == self.table_id]
        if self.match is not None:
            needle = self.match.lower()
            candidates = [t for t in candidates if needle in t.caption.lower() or needle in t.text().lower()]
        if self.table_index >= len(candidates):
            raise ConnectorError(
                f"{label}: no matching table at index {self.table_index} ({len(candidates)} candidate(s) of {len(tables)})",
                details={"source": label, "tables": len(tables), "candidates": len(candidates)},
            )
        return candidates[self.table_index]

    def read_markup(self, markup: str, label: str = "<html>", explicit: Any = None) -> Table:
        """Parse the selected table from an HTML string."""
        found = self.select(parse_tables(markup), label)
        rows = found.rows
        if self.header == "auto":
            header_count = found.header_rows
        else:
            header_count = 1 if self.header else 0
        if header_count and rows:
            # Several header rows are joined per column ("Sales 2024").
            stacked = [" ".join(dict.fromkeys(part for part in column if part)) for column in zip(*rows[:header_count])]
            columns = unique_names(stacked)
        else:
            columns = [f"column_{i}" for i in range(1, len(rows[0]) + 1)] if rows else []
        records = [
            {name: self.null_values.convert(value) for name, value in zip(columns, row)}
            for row in rows[header_count:]
        ]
        if explicit is not None:
            schema = explicit
        elif self.infer_types:
            schema = infer_text_schema(records, columns)
        else:
            schema = string_schema(columns)
        typed = coerce_rows(records, schema, source=label, on_error=self.on_type_error, first_row=header_count + 1)
        return Table(schema, list(typed), validate=False)

    def read_file(self, path: Path, ctx: Any = None) -> Table:
        with self.open_text(path, newline=None) as stream:
            markup = stream.read()
        return self.read_markup(markup, str(path), self.schema_for(path, ctx))


@SINKS.register(aliases=("htm", "html_table"))
class HtmlTableSink(FileSink):
    """Write a table as HTML.

    ``full_document`` wraps the table in a minimal page with ``title``;
    otherwise only the ``<table>`` fragment is written.  ``table_id``,
    ``css_class`` and ``caption`` decorate the table; numeric cells get
    ``class="num"`` (styled right-aligned in full documents).  Values are
    escaped; ``null`` is shown for missing values.
    """

    name = "html"
    streaming_append = False
    newline = None

    def __init__(
        self,
        path: Any,
        *,
        full_document: bool = True,
        title: str | None = None,
        caption: str | None = None,
        table_id: str | None = None,
        css_class: str | None = None,
        null: str = "",
        float_format: str | None = None,
        date_format: str | None = None,
        datetime_format: str | None = None,
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.full_document = bool(full_document)
        self.title = title
        self.caption = caption
        self.table_id = table_id
        self.css_class = css_class
        self.text_format = TextFormat(null=null, float_format=float_format, date_format=date_format, datetime_format=datetime_format)

    def render(self, table: Table) -> str:
        """The HTML for ``table``."""
        esc = html.escape
        attrs = ""
        if self.table_id:
            attrs += f' id="{esc(self.table_id)}"'
        if self.css_class:
            attrs += f' class="{esc(self.css_class)}"'
        numeric = {f.name for f in table.schema if f.dtype.is_numeric}
        lines = [f"<table{attrs}>"]
        if self.caption:
            lines.append(f"  <caption>{esc(self.caption)}</caption>")
        lines.append("  <thead>")
        lines.append("    <tr>" + "".join(f"<th>{esc(name)}</th>" for name in table.columns) + "</tr>")
        lines.append("  </thead>")
        lines.append("  <tbody>")
        for row in table.rows:
            cells = []
            for name in table.columns:
                text = esc(self.text_format.format(row[name])).replace("\n", "<br>")
                cells.append(f'<td class="num">{text}</td>' if name in numeric else f"<td>{text}</td>")
            lines.append("    <tr>" + "".join(cells) + "</tr>")
        lines.append("  </tbody>")
        lines.append("</table>")
        fragment = "\n".join(lines)
        if not self.full_document:
            return fragment + "\n"
        title = esc(self.title or self.caption or "Table")
        return (
            "<!DOCTYPE html>\n<html>\n<head>\n"
            f'<meta charset="{esc(self.encoding)}">\n'
            f"<title>{title}</title>\n"
            "<style>table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:2px 6px}"
            "td.num{text-align:right}</style>\n"
            "</head>\n<body>\n" + fragment + "\n</body>\n</html>\n"
        )

    def write_stream(self, stream: TextIO, table: Table, *, appending: bool) -> None:
        stream.write(self.render(table))

    def read_existing(self, target: Path) -> Table:
        source = HtmlTableSource(
            target,
            table_id=self.table_id,
            encoding=self.encoding,
            compression=self.compression,
            null_values=(self.text_format.null,),
        )
        return source.read()
