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
