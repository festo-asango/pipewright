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


def cache_key(
    step: Step,
    options: Mapping[str, Any],
    input_fingerprints: Mapping[str, str],
    *,
    workdir: str | Path | None = None,
    salt: str = "",
) -> str:
    """Deterministic key for running ``step`` with ``options`` on the given inputs."""
    signature = step.signature()
    signature["options"] = dict(options)
    payload: dict[str, Any] = {
        "version": CACHE_FORMAT_VERSION,
        "step": signature,
        "inputs": dict(sorted(input_fingerprints.items())),
    }
    if not step.inputs:
        payload["files"] = file_fingerprints(options, workdir)
    if salt:
        payload["salt"] = salt
    return stable_hash(payload, length=32)


class StepCache:
    """Directory-backed store of step outputs keyed by :func:`cache_key`.

    ``max_entries`` and ``max_age`` (seconds) bound the cache; :meth:`prune`
    applies them, evicting least recently used entries first, and runs
    automatically after each write when either limit is set.
    """

    def __init__(self, directory: str | Path, *, max_entries: int | None = None, max_age: float | None = None) -> None:
        self.directory = Path(directory).expanduser()
        self.max_entries = max_entries
        self.max_age = max_age
        self.stats = CacheStats()
        self._lock = threading.RLock()

    def _entry_dir(self, key: str) -> Path:
        if len(key) < 3 or not key.isalnum():
            raise PipelineError(f"invalid cache key {key!r}", details={"key": key})
        return self.directory / key[:2] / key

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and (self._entry_dir(key) / META_FILE).exists()

    def key_for(
        self,
        step: Step,
        options: Mapping[str, Any],
        inputs: Mapping[str, Table],
        *,
        workdir: str | Path | None = None,
    ) -> str:
        """:func:`cache_key` for running ``step`` with ``options`` on the ``inputs`` tables."""
        return cache_key(step, options, input_fingerprints(inputs), workdir=workdir)

    def get(self, key: str) -> Table | None:
        """Cached table for ``key`` or ``None``; corrupt entries are dropped."""
        entry_dir = self._entry_dir(key)
        with self._lock:
            if not (entry_dir / META_FILE).exists():
                self.stats.misses += 1
                return None
            try:
                table = read_table(entry_dir)
                meta = read_json(entry_dir / META_FILE)
            except PipelineError:
                self.stats.errors += 1
                self.stats.misses += 1
                shutil.rmtree(entry_dir, ignore_errors=True)
                return None
            meta["accessed_at"] = time.time()
            write_json(entry_dir / META_FILE, meta)
            self.stats.hits += 1
            return table

    def put(self, key: str, table: Table, *, step: str, metadata: Mapping[str, Any] | None = None) -> CacheEntry:
        """Store ``table`` under ``key`` (replacing any previous entry)."""
        entry_dir = self._entry_dir(key)
        with self._lock:
            stored = write_table(table, entry_dir)
            now = time.time()
            meta = {
                "key": key,
                "step": step,
                "created_at": now,
                "accessed_at": now,
                "rows": stored.rows,
                "size_bytes": stored.bytes,
                "version": CACHE_FORMAT_VERSION,
                "metadata": dict(metadata or {}),
            }
            write_json(entry_dir / META_FILE, meta)
            self.stats.writes += 1
            if self.max_entries is not None or self.max_age is not None:
                self.prune()
            return self._entry_from_meta(meta, entry_dir)

    @staticmethod
    def _entry_from_meta(meta: Mapping[str, Any], path: Path) -> CacheEntry:
        return CacheEntry(
            key=meta["key"],
            step=meta.get("step", ""),
            created_at=float(meta.get("created_at", 0.0)),
            accessed_at=float(meta.get("accessed_at", meta.get("created_at", 0.0))),
            rows=int(meta.get("rows", 0)),
            size_bytes=int(meta.get("size_bytes", 0)),
            path=path,
        )

    def entries(self) -> list[CacheEntry]:
        """All readable entries, most recently used first."""
        result: list[CacheEntry] = []
        if not self.directory.exists():
            return result
        for meta_path in self.directory.glob(f"*/*/{META_FILE}"):
            try:
                meta = read_json(meta_path)
                result.append(self._entry_from_meta(meta, meta_path.parent))
            except (PipelineError, KeyError, TypeError, ValueError):
                self.stats.errors += 1
        result.sort(key=lambda e: e.accessed_at, reverse=True)
        return result

    def _remove(self, entries: Iterable[CacheEntry]) -> int:
        count = 0
        for entry in entries:
            shutil.rmtree(entry.path, ignore_errors=True)
            count += 1
        self.stats.invalidations += count
        return count

    def invalidate(self, key: str | None = None, *, step: str | None = None) -> int:
        """Drop the entry for ``key`` or every entry produced by ``step``."""
        with self._lock:
            if key is not None:
                entry_dir = self._entry_dir(key)
                if not entry_dir.exists():
                    return 0
                shutil.rmtree(entry_dir, ignore_errors=True)
                self.stats.invalidations += 1
                return 1
            if step is None:
                raise PipelineError("invalidate() needs a key or a step id")
            return self._remove(e for e in self.entries() if e.step == step)

    def clear(self) -> int:
        """Remove every entry; returns how many were removed."""
        with self._lock:
            return self._remove(self.entries())

    def prune(self, *, max_entries: int | None = None, max_age: float | None = None) -> int:
        """Evict entries older than ``max_age`` and beyond ``max_entries`` (LRU)."""
        limit = max_entries if max_entries is not None else self.max_entries
        age = max_age if max_age is not None else self.max_age
        with self._lock:
            entries = self.entries()
            doomed: list[CacheEntry] = []
            if age is not None:
                cutoff = time.time() - age
                doomed.extend(e for e in entries if e.accessed_at < cutoff)
            survivors = [e for e in entries if e not in doomed]
            if limit is not None and len(survivors) > limit:
                doomed.extend(survivors[limit:])
            return self._remove(doomed)

    def size_bytes(self) -> int:
        return directory_size(self.directory) if self.directory.exists() else 0

    def describe(self) -> dict[str, Any]:
        """Summary for ``pipewright cache info`` style output."""
        entries = self.entries()
        steps: dict[str, int] = {}
        for entry in entries:
            steps[entry.step] = steps.get(entry.step, 0) + 1
        return {
            "directory": str(self.directory),
            "entries": len(entries),
            "size_bytes": self.size_bytes(),
            "steps": steps,
            "stats": self.stats.to_dict(),
        }

    def __repr__(self) -> str:
        return f"<StepCache {self.directory}>"


def input_fingerprints(tables: Mapping[str, Table]) -> dict[str, str]:
    """Fingerprint of each input table keyed by upstream step id."""
    return {step_id: table_fingerprint(table) for step_id, table in tables.items()}
