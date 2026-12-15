"""Polling file watcher based on modification-time and size snapshots.

Polling is portable and dependency-free; it is accurate enough for watching
pipeline configs and input drop directories.  A :class:`Snapshot` records
``(mtime_ns, size)`` per file; comparing two snapshots yields a
:class:`Changes` value::

    watcher = PollingWatcher("data/incoming", patterns=["*.csv"], interval=2)
    for changes in watcher.watch(timeout=60):
        for path in changes.created:
            process(path)
"""

from __future__ import annotations

import dataclasses
import threading
import time
from pathlib import Path
from typing import Callable, Iterable, Iterator

from ..core.errors import ConfigError
from .fs import PathLike, expand_glob

__all__ = ["Changes", "PollingWatcher", "Snapshot", "diff_snapshots", "take_snapshot"]

Snapshot = dict[Path, tuple[int, int]]


@dataclasses.dataclass(frozen=True)
class Changes:
    """Files created, modified and deleted between two snapshots (each sorted)."""

    created: tuple[Path, ...] = ()
    modified: tuple[Path, ...] = ()
    deleted: tuple[Path, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.created or self.modified or self.deleted)

    def summary(self) -> str:
        """Short description such as ``"2 created, 1 modified"``."""
        groups = (("created", self.created), ("modified", self.modified), ("deleted", self.deleted))
        return ", ".join(f"{len(paths)} {label}" for label, paths in groups if paths) or "no changes"


def take_snapshot(root: PathLike, patterns: Iterable[str] = ("**/*",), *, exclude: Iterable[str] = (),
                  include_hidden: bool = False) -> Snapshot:
    """Record ``(mtime_ns, size)`` for every file under ``root`` matching ``patterns``.

    Files that disappear while the snapshot is taken are silently skipped.
    """
    snapshot: Snapshot = {}
    root_path = Path(root)
    for rel in expand_glob(list(patterns), root_path, exclude=exclude, include_hidden=include_hidden):
        try:
            st = (root_path / rel).stat()
        except FileNotFoundError:
            continue
        snapshot[rel] = (st.st_mtime_ns, st.st_size)
    return snapshot
