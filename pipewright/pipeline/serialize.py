"""Persisting tables as JSON Lines plus a schema file.

The step cache and run checkpoints store a table as a directory holding
``data.jsonl`` (one JSON object per row) and ``schema.json``.  Values that
JSON cannot represent are encoded (dates as ISO strings, decimals as
strings, bytes as ``base64:`` strings, durations as seconds) and decoded
again through the schema on load, so a round trip restores the original
Python types for every typed column.  Files are written to a temporary name
and renamed into place so readers never observe partial output.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as _dt
import decimal
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping

from ..core.errors import PipelineError, SchemaError
from ..core.schema import Schema
from ..core.table import Table

DATA_FILE = "data.jsonl"
SCHEMA_FILE = "schema.json"


def encode_value(value: Any) -> Any:
    """JSON-compatible form of a table value."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return value
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, (bytes, bytearray)):
        return "base64:" + base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Mapping):
        return {str(k): encode_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [encode_value(v) for v in value]
    return str(value)


def encode_row(row: Mapping[str, Any]) -> str:
    return json.dumps({k: encode_value(v) for k, v in row.items()}, ensure_ascii=False, separators=(",", ":"))


def _atomic_write(path: Path, chunks: Any) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    written = 0
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as handle:
            for chunk in chunks:
                handle.write(chunk)
                written += len(chunk.encode("utf-8"))
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()
    return written
