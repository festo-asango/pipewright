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


def diff_snapshots(old: Snapshot, new: Snapshot) -> Changes:
    """Compare two snapshots; a file counts as modified when its mtime or size changed."""
    created = sorted(path for path in new if path not in old)
    deleted = sorted(path for path in old if path not in new)
    modified = sorted(path for path, stamp in new.items() if path in old and old[path] != stamp)
    return Changes(tuple(created), tuple(modified), tuple(deleted))


class PollingWatcher:
    """Poll the files under ``root`` matching ``patterns`` every ``interval`` seconds and report changes."""

    def __init__(self, root: PathLike, *, patterns: Iterable[str] = ("**/*",), exclude: Iterable[str] = (),
                 include_hidden: bool = False, interval: float = 1.0, clock: Callable[[], float] = time.monotonic) -> None:
        if interval <= 0:
            raise ConfigError("watch interval must be positive", details={"interval": interval})
        self.root = Path(root)
        self.patterns = list(patterns)
        self.exclude = list(exclude)
        self.include_hidden = include_hidden
        self.interval = interval
        self._clock = clock
        self._stop = threading.Event()
        self._snapshot = self._take()

    def _take(self) -> Snapshot:
        if not self.root.is_dir():
            return {}
        return take_snapshot(self.root, self.patterns, exclude=self.exclude, include_hidden=self.include_hidden)

    def poll(self) -> Changes:
        """Take a new snapshot and return what changed since the previous poll."""
        current = self._take()
        changes = diff_snapshots(self._snapshot, current)
        self._snapshot = current
        return changes

    def stop(self) -> None:
        """Ask a running :meth:`watch` loop to finish after its current poll."""
        self._stop.set()

    def watch(self, *, timeout: float | None = None, max_events: int | None = None) -> Iterator[Changes]:
        """Yield non-empty :class:`Changes` until stopped, ``timeout`` passes or ``max_events`` were yielded."""
        self._stop.clear()
        deadline = None if timeout is None else self._clock() + timeout
        emitted = 0
        while not self._stop.is_set():
            changes = self.poll()
            if changes:
                yield changes
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    return
            if deadline is not None and self._clock() >= deadline:
                return
            self._stop.wait(self.interval)
