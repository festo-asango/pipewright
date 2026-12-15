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
