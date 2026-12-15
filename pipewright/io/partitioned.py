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
