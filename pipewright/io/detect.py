"""Format detection and the :func:`open_source` / :func:`open_sink` factories.

The format is taken from an explicit ``format`` argument, else from the file
extension (compression suffixes are ignored: ``events.jsonl.gz`` is JSON
Lines), else from the shape of a directory (``key=value`` sub-directories
mean a partitioned dataset), else by sniffing the first bytes of the file.
Connectors are looked up by name in :data:`~pipewright.core.registry.SOURCES`
and :data:`~pipewright.core.registry.SINKS`, so third-party formats plug in
by registering a class and, optionally, an extension.
"""

from __future__ import annotations

import glob
import os
import re
import threading
from pathlib import Path
from typing import Any

from ..core.errors import ConfigError, ConnectorError, NotFoundError
from ..core.interfaces import Sink, Source
from ..core.registry import SINKS, SOURCES
from .compression import NONE, open_binary_reader, sniff_compression, split_compression_suffix
from .paths import has_glob, is_url, natural_key

_lock = threading.Lock()

_EXTENSIONS: dict[str, str] = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".tab": "tsv",
    ".psv": "psv",
    ".json": "json",
    ".geojson": "json",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".jsonlines": "jsonl",
    ".ldjson": "jsonl",
    ".sqlite": "sqlite",
    ".sqlite3": "sqlite",
    ".db": "sqlite",
    ".xml": "xml",
    ".md": "markdown",
    ".markdown": "markdown",
    ".html": "html",
    ".htm": "html",
    ".fwf": "fixed_width",
}

_PARTITION_DIR_RE = re.compile(r"^[^=/\\]+=[^/\\]*$")
_MD_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
_SNIFF_BYTES = 4096


def register_extension(extension: str, fmt: str, *, replace: bool = False) -> None:
    """Map a file extension (``".parq"``) to a registered format name."""
    ext = extension.lower() if extension.startswith(".") else "." + extension.lower()
    with _lock:
        current = _EXTENSIONS.get(ext)
        if current is not None and current != fmt and not replace:
            raise ConfigError(f"extension {ext!r} is already mapped to {current!r}")
        _EXTENSIONS[ext] = fmt
