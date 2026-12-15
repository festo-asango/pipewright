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


def _is_separator(line: str) -> bool:
    cells = split_cells(line)
    return bool(cells) and all(_SEPARATOR_CELL_RE.match(cell.replace(" ", "")) for cell in cells)


def _alignment(cell: str) -> str | None:
    cell = cell.replace(" ", "")
    if cell.startswith(":") and cell.endswith(":"):
        return "center"
    if cell.endswith(":"):
        return "right"
    if cell.startswith(":"):
        return "left"
    return None


def find_tables(text: str) -> list[MarkdownTable]:
    """Every pipe table in ``text`` with the nearest preceding heading.

    Tables inside fenced code blocks are ignored.
    """
    lines = text.splitlines()
    tables: list[MarkdownTable] = []
    heading: str | None = None
    in_fence = False
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            index += 1
            continue
        if in_fence:
            index += 1
            continue
        match = _HEADING_RE.match(line)
        if match:
            heading = match.group(2)
            index += 1
            continue
        if "|" in line and index + 1 < len(lines) and _is_separator(lines[index + 1]):
            header = split_cells(line)
            alignments = [_alignment(cell) for cell in split_cells(lines[index + 1])]
            body: list[list[str]] = []
            cursor = index + 2
            while cursor < len(lines) and "|" in lines[cursor] and lines[cursor].strip():
                body.append(split_cells(lines[cursor]))
                cursor += 1
            tables.append(MarkdownTable(header, alignments, body, index + 1, heading))
            index = cursor
            continue
        index += 1
    return tables


def strip_markup(text: str) -> str:
    """Remove common inline formatting (code spans, emphasis, links)."""
    for pattern, replacement in _MARKUP_RES:
        text = pattern.sub(replacement, text)
    return text


@SOURCES.register(aliases=("md",))
class MarkdownSource(FileSource):
    """Read a pipe table from a Markdown document.

    ``table_index`` picks among the tables (after filtering by ``heading``,
    a case-insensitive substring of the closest preceding heading).
    ``strip_markup`` removes inline formatting from cells; ``<br>`` becomes a
    newline.  Typing follows ``schema`` or inference, after ``null_values``.
    """

    name = "markdown"

    def __init__(
        self,
        path: Any,
        *,
        table_index: int = 0,
        heading: str | None = None,
        strip_markup: bool = True,
        infer_types: bool = True,
        null_values: Sequence[str] | str | None = ("",),
        on_type_error: str = "raise",
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.table_index = check_non_negative("table_index", table_index, allow_none=False) or 0
        self.heading = heading
        self.strip_markup = bool(strip_markup)
        self.infer_types = bool(infer_types)
        self.null_values = NullValues(null_values)
        self.on_type_error = check_choice("on_type_error", on_type_error, ("raise", "null"))

    def select_table(self, text: str, label: str) -> MarkdownTable:
        """The table this source reads from ``text``."""
        tables = find_tables(text)
        if self.heading is not None:
            needle = self.heading.lower()
            tables = [t for t in tables if t.heading and needle in t.heading.lower()]
        if self.table_index >= len(tables):
            where = f" under a heading matching {self.heading!r}" if self.heading else ""
            raise ConnectorError(
                f"{label} has {len(tables)} table(s){where}; table_index {self.table_index} is out of range",
                details={"source": label, "tables": len(tables)},
            )
        return tables[self.table_index]

    def _cell(self, text: str) -> str:
        text = _BREAK_RE.sub("\n", text)
        return strip_markup(text) if self.strip_markup else text

    def read_text(self, text: str, label: str = "<markdown>", ctx: Any = None, path: Path | None = None) -> Table:
        """Parse the selected table from Markdown text."""
        found = self.select_table(text, label)
        columns = unique_names(self._cell(cell) for cell in found.header)
        width = len(columns)
        rows = []
        for cells in found.rows:
            cells = (cells + [""] * width)[:width]
            rows.append({name: self.null_values.convert(self._cell(cell)) for name, cell in zip(columns, cells)})
        explicit = self.schema_for(path, ctx)
        if explicit is not None:
            schema = explicit
        elif self.infer_types:
            schema = infer_text_schema(rows, columns)
        else:
            schema = string_schema(columns)
        first = found.line + 2
        typed = coerce_rows(rows, schema, source=label, on_error=self.on_type_error, first_row=first)
        return Table(schema, list(typed), validate=False)

    def read_file(self, path: Path, ctx: Any = None) -> Table:
        with self.open_text(path, newline=None) as stream:
            text = stream.read()
        return self.read_text(text, str(path), ctx, path)


def escape_cell(text: str) -> str:
    """Escape pipes and turn line breaks into ``<br>`` so a value fits one cell."""
    return text.replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>")


def render_table(
    table: Table,
    *,
    text_format: TextFormat | None = None,
    align: str | Mapping[str, str] = "auto",
    pretty: bool = True,
    include_header: bool = True,
) -> list[str]:
    """Lines of a Markdown table for ``table``."""
    fmt = text_format or TextFormat()
    names = table.columns
    header = [escape_cell(name) for name in names]
    body = [[escape_cell(fmt.format(row[name])) for name in names] for row in table.rows]
    alignments: list[str | None] = []
    for name in names:
        dtype = table.schema.field(name).dtype
        choice = align.get(name, "auto") if isinstance(align, Mapping) else align
        if choice == "auto":
            choice = "right" if dtype.is_numeric else None
        if choice not in _ALIGNMENTS:
            raise ConfigError(f"invalid alignment {choice!r} for column {name!r}")
        alignments.append(choice)
    widths = [3 + (a in ("left", "center")) + (a in ("right", "center")) for a in alignments]
    if pretty:
        for line in [header, *body]:
            widths = [max(w, len(cell)) for w, cell in zip(widths, line)]

    def render(cells: list[str]) -> str:
        if not pretty:
            return "| " + " | ".join(cells) + " |"
        padded = [
            cell.rjust(width) if alignment == "right" else cell.center(width) if alignment == "center" else cell.ljust(width)
            for cell, width, alignment in zip(cells, widths, alignments)
        ]
        return "| " + " | ".join(padded) + " |"

    separator = []
    for width, alignment in zip(widths, alignments):
        left = ":" if alignment in ("left", "center") else ""
        right = ":" if alignment in ("right", "center") else ""
        separator.append(left + "-" * max(width - len(left) - len(right), 3) + right)
    lines = []
    if include_header:
        lines.append(render(header))
        lines.append("| " + " | ".join(separator) + " |")
    lines.extend(render(row) for row in body)
    return lines


@SINKS.register(aliases=("md",))
class MarkdownSink(FileSink):
    """Write a table as a Markdown pipe table.

    ``title`` adds a heading (``heading_level`` sets its depth) above the
    table.  ``align`` is ``auto`` (numbers right), a single alignment or a
    mapping per column; ``pretty`` pads cells into straight columns.
    Appending adds rows below the existing table without a new header.
    """

    name = "markdown"
    newline = None

    def __init__(
        self,
        path: Any,
        *,
        title: str | None = None,
        heading_level: int = 2,
        align: str | Mapping[str, str] = "auto",
        pretty: bool = True,
        null: str = "",
        float_format: str | None = None,
        date_format: str | None = None,
        datetime_format: str | None = None,
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        if not 1 <= int(heading_level) <= 6:
            raise ConfigError("heading_level must be between 1 and 6")
        self.title = title
        self.heading_level = int(heading_level)
        self.align = align
        self.pretty = bool(pretty)
        self.text_format = TextFormat(null=null, float_format=float_format, date_format=date_format, datetime_format=datetime_format)

    def write_stream(self, stream: TextIO, table: Table, *, appending: bool) -> None:
        if self.title and not appending:
            stream.write(f"{'#' * self.heading_level} {self.title}\n\n")
        lines = render_table(
            table,
            text_format=self.text_format,
            align=self.align,
            pretty=self.pretty,
            include_header=not appending,
        )
        stream.write("\n".join(lines) + "\n")
