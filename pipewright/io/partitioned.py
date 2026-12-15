"""Partitioned datasets: one directory level per partition column.

``PartitionedSink`` splits a table by the values of ``partition_by`` columns
and writes each part with any registered file sink into
``root/col=value/.../part-00000.csv``.  ``PartitionedSource`` walks such a
tree, prunes partitions with optional filters, reads every data file with
the matching source and restores the partition columns from the directory
names.  Values are percent-escaped in directory names, nulls use a
marker value, and a ``_schema.json`` file at the root records the full schema
so the partition columns come back with their original types.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import urllib.parse
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError
from ..core.interfaces import Sink, Source, WriteResult
from ..core.registry import SINKS, SOURCES
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType
from .base import InheritedOptions, check_cancelled, check_choice, concat_tables, record_read, record_write
from .compression import compression_suffix, normalize_compression
from .detect import extension_map, format_from_extension, open_sink, open_source
from .paths import is_ignored_name, natural_key, resolve_path
from .values import TextFormat, infer_text_column
from .writing import write_text_file

DEFAULT_NULL = "__null__"
DATASET_FILE = "_schema.json"
#: Characters escaped in directory names (Hive compatible), plus control characters.
_UNSAFE = set('"#%\'*/:=?\\\x7f{}[]^<>|')
_PART_DIR_RE = re.compile(r"^(?P<key>[^=]+)=(?P<value>.*)$")
_MODES = ("overwrite", "overwrite_partitions", "append", "error", "ignore")
_TEXT = TextFormat()


def escape_value(value: Any, null: str = DEFAULT_NULL) -> str:
    """Directory-safe text for a partition value."""
    if value is None:
        return null
    text = _TEXT.format(value)
    if text == "":
        return null
    return "".join(f"%{ord(ch):02X}" if ch in _UNSAFE or ord(ch) < 32 else ch for ch in text)


def unescape_value(text: str, null: str = DEFAULT_NULL) -> str | None:
    """Inverse of :func:`escape_value` (``None`` for the null marker)."""
    if text == null:
        return None
    return urllib.parse.unquote(text)


def partition_dir(keys: Sequence[str], values: Sequence[Any], null: str = DEFAULT_NULL) -> Path:
    """Relative directory for one combination of partition values."""
    return Path(*(f"{escape_value(key, null)}={escape_value(value, null)}" for key, value in zip(keys, values)))


def parse_partition_path(relative: Path, null: str = DEFAULT_NULL) -> dict[str, str | None]:
    """Partition values encoded in the directories of ``relative`` (a file path)."""
    values: dict[str, str | None] = {}
    for part in relative.parent.parts:
        match = _PART_DIR_RE.match(part)
        if match is None:
            raise ConnectorError(f"directory {part!r} is not a key=value partition", details={"path": str(relative)})
        values[urllib.parse.unquote(match.group("key"))] = unescape_value(match.group("value"), null)
    return values


def _extension_for(fmt: str) -> str:
    for ext, name in extension_map().items():
        if name == fmt:
            return ext
    return "." + fmt


def _read_dataset_file(root: Path) -> dict[str, Any] | None:
    target = root / DATASET_FILE
    if not target.is_file():
        return None
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConnectorError(f"cannot read {target}: {exc}", details={"path": str(target)}) from exc
    return document if isinstance(document, dict) else None


@SINKS.register(aliases=("hive",))
class PartitionedSink(InheritedOptions, Sink):
    """Write a table as a directory tree partitioned by column values.

    ``format`` names the file sink used for each part (any registered sink)
    and ``options`` are passed to it; ``compression`` adds a codec suffix to
    file names.  ``mode``: ``overwrite`` replaces the whole dataset,
    ``overwrite_partitions`` only the partitions present in the new data,
    ``append`` adds files, ``error`` fails if the dataset exists, ``ignore``
    skips the write.  ``max_rows_per_file`` splits large partitions.
    Partition columns are dropped from the files unless
    ``keep_partition_columns`` is set.
    """

    name = "partitioned"

    def __init__(
        self,
        path: str | os.PathLike,
        *,
        partition_by: str | Sequence[str],
        format: str = "csv",
        options: Mapping[str, Any] | None = None,
        mode: str = "overwrite",
        compression: str | None = None,
        file_prefix: str = "part",
        max_rows_per_file: int | None = None,
        keep_partition_columns: bool = False,
        null_value: str = DEFAULT_NULL,
        max_partitions: int = 10_000,
    ) -> None:
        self.path = path
        self.partition_by = [partition_by] if isinstance(partition_by, str) else list(partition_by)
        if not self.partition_by:
            raise ConfigError("partition_by needs at least one column")
        if len(set(self.partition_by)) != len(self.partition_by):
            raise ConfigError("partition_by lists a column twice")
        self.format = format
        self.options = dict(options or {})
        for reserved in ("path", "mode"):
            if reserved in self.options:
                raise ConfigError(f"option {reserved!r} is controlled by the partitioned sink")
        self.mode = check_choice("mode", mode, _MODES)
        self.compression = normalize_compression(compression)
        if not re.match(r"^[\w.-]+$", file_prefix):
            raise ConfigError(f"invalid file_prefix {file_prefix!r}")
        self.file_prefix = file_prefix
        if max_rows_per_file is not None and max_rows_per_file <= 0:
            raise ConfigError("max_rows_per_file must be positive")
        self.max_rows_per_file = max_rows_per_file
        self.keep_partition_columns = bool(keep_partition_columns)
        if not null_value or any(ch in _UNSAFE for ch in null_value):
            raise ConfigError(f"invalid null_value {null_value!r}")
        self.null_value = null_value
        self.max_partitions = int(max_partitions)
