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
