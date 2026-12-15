"""Content-addressed cache of step outputs.

The key of a step execution is a :func:`~pipewright.core.ids.stable_hash`
over the step's kind, component, resolved options, function identity (for
Python function steps) and the fingerprints of its input tables.  Source
steps additionally fingerprint the size and modification time of local files
named by ``path``-like options, so editing an input file invalidates the
cached read.

Each entry is a directory ``<cache_dir>/<key[:2]>/<key>/`` holding the
table (see :mod:`.serialize`) and ``meta.json`` with the step id, creation
and last access time.
"""

from __future__ import annotations

import dataclasses
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..core.errors import PipelineError
from ..core.ids import stable_hash
from ..core.table import Table
from .serialize import directory_size, read_json, read_table, table_fingerprint, write_json, write_table
from .step import Step

CACHE_FORMAT_VERSION = 1
META_FILE = "meta.json"
PATH_OPTIONS = ("path", "paths", "file", "files", "filename", "database", "db")


@dataclasses.dataclass
class CacheStats:
    """Counters for one :class:`StepCache` instance."""

    hits: int = 0
    misses: int = 0
    writes: int = 0
    invalidations: int = 0
    errors: int = 0

    @property
    def lookups(self) -> int:
        return self.hits + self.misses

    @property
    def hit_rate(self) -> float:
        return self.hits / self.lookups if self.lookups else 0.0

    def to_dict(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        data["hit_rate"] = round(self.hit_rate, 4)
        return data


@dataclasses.dataclass(frozen=True)
class CacheEntry:
    """Metadata of one cached output."""

    key: str
    step: str
    created_at: float
    accessed_at: float
    rows: int
    size_bytes: int
    path: Path

    def to_dict(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        data["path"] = str(self.path)
        return data


def file_fingerprints(options: Mapping[str, Any], workdir: str | Path | None = None) -> dict[str, Any]:
    """Size and mtime of existing local files referenced by path-like options."""
    base = Path(workdir) if workdir is not None else Path.cwd()
    found: dict[str, Any] = {}
    for key in PATH_OPTIONS:
        value = options.get(key)
        candidates = value if isinstance(value, (list, tuple)) else [value]
        for item in candidates:
            if not isinstance(item, str) or "://" in item:
                continue
            path = Path(item).expanduser()
            if not path.is_absolute():
                path = base / path
            try:
                stat = path.stat()
            except OSError:
                continue
            if path.is_file():
                found[str(path)] = [stat.st_size, stat.st_mtime_ns]
    return found
