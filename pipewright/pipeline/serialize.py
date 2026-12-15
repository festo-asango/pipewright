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


def write_json(path: str | Path, data: Any) -> None:
    """Atomically write ``data`` as pretty JSON."""
    _atomic_write(Path(path), [json.dumps(data, indent=2, sort_keys=True, default=str) + "\n"])


def read_json(path: str | Path) -> Any:
    target = Path(path)
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PipelineError(f"missing file {target}", details={"path": str(target)}) from None
    except json.JSONDecodeError as exc:
        raise PipelineError(f"corrupt JSON in {target}: {exc.msg}", details={"path": str(target)}) from None


@dataclasses.dataclass(frozen=True)
class StoredTable:
    """Location and size of a table written by :func:`write_table`."""

    directory: Path
    rows: int
    bytes: int

    @property
    def data_path(self) -> Path:
        return self.directory / DATA_FILE

    @property
    def schema_path(self) -> Path:
        return self.directory / SCHEMA_FILE


def write_table(table: Table, directory: str | Path) -> StoredTable:
    """Write ``table`` into ``directory`` as ``data.jsonl`` + ``schema.json``."""
    target = Path(directory)
    size = _atomic_write(target / DATA_FILE, (encode_row(row) + "\n" for row in table.rows))
    schema_text = table.schema.to_json() + "\n"
    size += _atomic_write(target / SCHEMA_FILE, [schema_text])
    return StoredTable(target, table.num_rows, size)


def read_table(directory: str | Path, *, strict: bool = False) -> Table:
    """Load a table written by :func:`write_table`, restoring column types."""
    source = Path(directory)
    try:
        schema = Schema.from_json((source / SCHEMA_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PipelineError(f"no stored table in {source}", details={"path": str(source)}) from None
    except (json.JSONDecodeError, SchemaError) as exc:
        raise PipelineError(f"corrupt schema in {source}: {exc}", details={"path": str(source)}) from None
    rows = []
    try:
        with (source / DATA_FILE).open(encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    raw = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise PipelineError(
                        f"corrupt row {number} in {source / DATA_FILE}: {exc.msg}", details={"path": str(source)}
                    ) from None
                rows.append(schema.coerce_row(raw, strict=strict))
    except FileNotFoundError:
        raise PipelineError(f"missing {DATA_FILE} in {source}", details={"path": str(source)}) from None
    return Table(schema, rows, validate=False)


def table_fingerprint(table: Table) -> str:
    """Content digest of a table (schema and rows, in order)."""
    digest = hashlib.sha256()
    digest.update(table.schema.to_json(indent=None).encode("utf-8"))
    for row in table.rows:
        digest.update(b"\n")
        digest.update(json.dumps({k: encode_value(v) for k, v in row.items()}, sort_keys=True, default=str).encode("utf-8"))
    return digest.hexdigest()[:16]


def directory_size(path: str | Path) -> int:
    """Total size in bytes of the files below ``path``."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total
