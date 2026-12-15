"""Writing command results: tables, key-value blocks, JSON and status words.

Results go to standard output and diagnostics to standard error.  With
``--json`` every command prints exactly one JSON document on standard
output, so scripts can rely on it; human-readable rendering only happens
without it.  Colour is applied only when the stream is a terminal (or
``FORCE_COLOR`` is set) and never with ``--no-color`` or ``NO_COLOR``.
"""

from __future__ import annotations

import base64
import csv
import dataclasses
import datetime as _dt
import decimal
import enum
import io
import json
import math
import sys
from pathlib import Path
from typing import IO, Any, Callable, Iterable, Mapping, Sequence

from ..core.errors import ConfigError
from ..core.table import Table
from ..util.terminal import pad, style, supports_color, truncate_visible, visible_width

TABLE_FORMATS = ("text", "markdown", "json", "jsonl", "csv", "tsv")

#: Colour of each status word; unknown words are printed unstyled.
STATUS_COLORS: dict[str, str] = {
    "ok": "green",
    "success": "green",
    "succeeded": "green",
    "passed": "green",
    "pass": "green",
    "enabled": "green",
    "created": "green",
    "failed": "red",
    "fail": "red",
    "error": "red",
    "timeout": "red",
    "warning": "yellow",
    "skipped": "yellow",
    "cancelled": "yellow",
    "missed": "yellow",
    "disabled": "yellow",
    "exists": "yellow",
    "paused": "yellow",
    "running": "cyan",
    "pending": "cyan",
    "cached": "blue",
    "info": "blue",
}


def jsonable(value: Any) -> Any:
    """Convert ``value`` into something :func:`json.dumps` accepts.

    Dates and times become ISO strings, durations seconds, decimals strings
    (to keep their precision), bytes base64, sets sorted lists, tables
    lists of row objects and objects with ``to_dict`` their dictionary.
    Non-finite floats become ``null`` because JSON has no spelling for them.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, enum.Enum):
        return jsonable(value.value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Table):
        return [jsonable(row) for row in value.rows]
    if isinstance(value, Mapping):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted((jsonable(v) for v in value), key=repr)
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        return jsonable(to_dict())
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return jsonable(dataclasses.asdict(value))
    return str(value)


def dumps_json(data: Any, *, indent: int | None = 2) -> str:
    """Serialise ``data`` (after :func:`jsonable`) with stable key order."""
    return json.dumps(jsonable(data), indent=indent, ensure_ascii=False, allow_nan=False)


def format_cell(value: Any, *, null: str = "null") -> str:
    """Human-readable text for one table cell."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return null
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format(value, ".10g")
    if isinstance(value, _dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (list, dict)):
        return json.dumps(jsonable(value), ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, (bytes, bytearray)):
        return "0x" + bytes(value).hex()
    return str(value).replace("\r\n", "\\n").replace("\n", "\\n").replace("\t", "\\t")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, decimal.Decimal)) and not isinstance(value, bool)


def render_text_table(
    table: Table,
    *,
    max_rows: int | None = None,
    max_width: int = 40,
    color: bool = False,
    show_types: bool = False,
    footer: bool = True,
    null: str = "null",
) -> str:
    """Render ``table`` as an aligned grid with a header rule.

    Numbers are right-aligned, nulls (spelled ``null``) dimmed, cells cut to
    ``max_width`` columns; ``show_types`` adds a row with column types under
    the header.
    """
    names = table.columns
    if not names:
        return "(no columns)"
    rows = table.rows if max_rows is None else table.rows[: max(max_rows, 0)]
    cells: list[list[tuple[str, bool, bool]]] = []
    for row in rows:
        line = []
        for name in names:
            value = row[name]
            text = truncate_visible(format_cell(value, null=null), max_width)
            line.append((text, _is_number(value), value is None))
        cells.append(line)
    headers = [truncate_visible(name, max_width) for name in names]
    types = [table.schema.dtype_of(name).value for name in names]
    widths = [visible_width(h) for h in headers]
    if show_types:
        widths = [max(w, len(t)) for w, t in zip(widths, types)]
    for line in cells:
        widths = [max(w, visible_width(text)) for w, (text, _, _) in zip(widths, line)]
    out = ["  ".join(style(pad(h, w), bold=True, enabled=color) for h, w in zip(headers, widths)).rstrip()]
    if show_types:
        out.append("  ".join(style(pad(t, w), dim=True, enabled=color) for t, w in zip(types, widths)).rstrip())
    out.append("  ".join("-" * w for w in widths))
    for line in cells:
        parts = []
        for (text, numeric, is_null), width in zip(line, widths):
            padded = pad(text, width, "right" if numeric else "left")
            parts.append(style(padded, dim=True, enabled=color) if is_null else padded)
        out.append("  ".join(parts).rstrip())
    if footer:
        hidden = table.num_rows - len(rows)
        noun = "row" if table.num_rows == 1 else "rows"
        summary = f"({table.num_rows} {noun}" + (f", showing first {len(rows)})" if hidden > 0 else ")")
        out.append(style(summary, dim=True, enabled=color))
    return "\n".join(out)


def _markdown_cell(text: str) -> str:
    return text.replace("\\", "\\\\").replace("|", "\\|")


def render_markdown_table(table: Table, *, max_rows: int | None = None) -> str:
    """GitHub-flavoured Markdown table; numeric columns are right-aligned."""
    names = table.columns
    rows = table.rows if max_rows is None else table.rows[: max(max_rows, 0)]
    numeric = [table.schema.dtype_of(n).is_numeric for n in names]
    lines = ["| " + " | ".join(_markdown_cell(n) for n in names) + " |"]
    lines.append("|" + "|".join(" ---: " if num else " --- " for num in numeric) + "|")
    for row in rows:
        lines.append("| " + " | ".join(_markdown_cell(format_cell(row[n], null="")) for n in names) + " |")
    return "\n".join(lines)


def render_delimited(table: Table, *, delimiter: str = ",", max_rows: int | None = None) -> str:
    """CSV (or TSV) text with a header row; nulls are empty fields."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\n")
    writer.writerow(table.columns)
    rows = table.rows if max_rows is None else table.rows[: max(max_rows, 0)]
    for row in rows:
        writer.writerow(["" if row[n] is None else format_cell(row[n]) for n in table.columns])
    return buffer.getvalue().rstrip("\n")


def render_table(table: Table, fmt: str = "text", *, max_rows: int | None = None, color: bool = False, **options: Any) -> str:
    """Render ``table`` in one of :data:`TABLE_FORMATS`."""
    if fmt == "text":
        return render_text_table(table, max_rows=max_rows, color=color, **options)
    if fmt == "markdown":
        return render_markdown_table(table, max_rows=max_rows)
    if fmt in ("csv", "tsv"):
        return render_delimited(table, delimiter="," if fmt == "csv" else "\t", max_rows=max_rows)
    shown = table.rows if max_rows is None else table.rows[: max(max_rows, 0)]
    if fmt == "json":
        return dumps_json(shown)
    if fmt == "jsonl":
        return "\n".join(dumps_json(row, indent=None) for row in shown)
    raise ConfigError(f"unknown table format {fmt!r}; use one of {', '.join(TABLE_FORMATS)}", details={"format": fmt})


class Output:
    """Destination of everything a command prints.

    The streams are looked up at write time when not given explicitly, so
    redirections installed after construction (as test harnesses do) are
    honoured.
    """

    def __init__(
        self,
        stdout: IO[str] | None = None,
        stderr: IO[str] | None = None,
        *,
        json_mode: bool = False,
        color: bool | None = None,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.json_mode = json_mode
        self._color = color

    @property
    def stdout(self) -> IO[str]:
        return self._stdout if self._stdout is not None else sys.stdout

    @property
    def stderr(self) -> IO[str]:
        return self._stderr if self._stderr is not None else sys.stderr

    @property
    def color(self) -> bool:
        """Whether ANSI styling is used on standard output."""
        if self._color is None:
            return supports_color(self.stdout)
        return self._color

    @property
    def error_color(self) -> bool:
        if self._color is None:
            return supports_color(self.stderr)
        return self._color

    # Primitives

    def print(self, text: str = "", *, err: bool = False) -> None:
        stream = self.stderr if err else self.stdout
        stream.write(text + "\n")
        stream.flush()

    def style(self, text: str, fg: str | None = None, *, err: bool = False, **attributes: bool) -> str:
        """Style ``text`` if colour is enabled for the target stream."""
        return style(text, fg, enabled=self.error_color if err else self.color, **attributes)

    def status(self, word: str, *, err: bool = False) -> str:
        """``word`` coloured by its meaning (green for success, red for failures...)."""
        color = STATUS_COLORS.get(str(word).lower())
        return self.style(str(word), color, err=err, bold=color in ("red", "green")) if color else str(word)

    # Structured output

    def json(self, data: Any) -> None:
        self.print(dumps_json(data))

    def emit(self, data: Any, text: str | Callable[[], str] | None = None) -> None:
        """Print ``data`` as JSON in JSON mode, else ``text`` (or ``data`` itself)."""
        if self.json_mode:
            self.json(data)
            return
        rendered = text() if callable(text) else text
        self.print(str(data) if rendered is None else rendered)

    def table(self, table: Table, fmt: str | None = None, *, max_rows: int | None = None, title: str | None = None, **options: Any) -> None:
        """Print ``table``; the format defaults to ``json`` in JSON mode and ``text`` otherwise."""
        fmt = fmt or ("json" if self.json_mode else "text")
        if title and fmt == "text":
            self.print(self.style(title, bold=True))
        self.print(render_table(table, fmt, max_rows=max_rows, color=self.color, **options))

    def key_values(self, pairs: Mapping[str, Any] | Iterable[tuple[str, Any]], *, title: str | None = None, indent: int = 0) -> None:
        """Aligned ``key: value`` lines; ``None`` values print as ``-``."""
        items = list(pairs.items() if isinstance(pairs, Mapping) else pairs)
        if title:
            self.print(" " * indent + self.style(title, bold=True))
            indent += 2
        width = max((len(str(k)) for k, _ in items), default=0)
        for key, value in items:
            text = "-" if value is None else (format_cell(value) if not isinstance(value, str) else value)
            label = self.style(f"{str(key) + ':':<{width + 1}}", dim=True)
            self.print(f"{' ' * indent}{label} {text}")

    def bullet_list(self, items: Sequence[str], *, indent: int = 2) -> None:
        for item in items:
            self.print(f"{' ' * indent}- {item}")

    # Diagnostics

    def note(self, message: str) -> None:
        """Informational message on standard error (suppressed in JSON mode)."""
        if not self.json_mode:
            self.print(message, err=True)

    def warn(self, message: str) -> None:
        self.print(f"{self.style('warning:', 'yellow', err=True, bold=True)} {message}", err=True)

    def success(self, message: str) -> None:
        """A one-line confirmation on standard output (text mode only)."""
        if not self.json_mode:
            self.print(f"{self.style('ok', 'green', bold=True)} {message}")
