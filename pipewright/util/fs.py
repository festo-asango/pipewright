"""File system helpers: atomic writes, temporary directories, locks, globbing and listings.

* :func:`atomic_write` writes to a temporary file in the target directory
  and renames it into place, so readers never observe a half-written file.
* :class:`FileLock` is an inter-process advisory lock using ``fcntl.flock``
  where available and an exclusive lock file elsewhere.
* :func:`expand_glob` supports ``**`` and exclusion patterns.
* :func:`render_tree` and :func:`format_listing` render directories for people.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import os
import re
import shutil
import stat
import tempfile
import threading
import time
from pathlib import Path
from typing import IO, Any, Iterable, Iterator

from ..core.errors import ConfigError
from .errors import LockTimeout
from .numbers import humanize_bytes

try:  # pragma: no cover - platform dependent
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

__all__ = [
    "FileInfo", "FileLock", "atomic_write", "expand_glob", "format_listing", "glob_to_regex", "list_files",
    "render_tree", "temp_directory",
]

PathLike = str | os.PathLike[str]
_GLOB_CHARS = frozenset("*?[")


@contextlib.contextmanager
def atomic_write(path: PathLike, mode: str = "w", *, encoding: str | None = "utf-8", overwrite: bool = True, fsync: bool = True,
                 permissions: int | None = None) -> Iterator[IO[Any]]:
    """Open a temporary file that replaces ``path`` when the block exits cleanly.

    If the block raises, the temporary file is removed and ``path`` is left
    untouched.  The existing file's permission bits are kept unless
    ``permissions`` is given.  Mode ``"x"`` (or ``overwrite=False``) refuses
    to replace an existing file.
    """
    if mode not in ("w", "wt", "wb", "x", "xt", "xb"):
        raise ConfigError("atomic_write mode must be 'w', 'wb', 'x' or 'xb'", details={"mode": mode})
    target = Path(path)
    if ("x" in mode or not overwrite) and target.exists():
        raise FileExistsError(f"refusing to overwrite existing file {str(target)!r}")
    target.parent.mkdir(parents=True, exist_ok=True)
    binary = "b" in mode
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb" if binary else "w", encoding=None if binary else encoding) as handle:
            yield handle
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        if permissions is None and target.exists():
            permissions = stat.S_IMODE(target.stat().st_mode)
        elif permissions is None:
            umask = os.umask(0)
            os.umask(umask)
            permissions = 0o666 & ~umask
        os.chmod(temp_name, permissions)
        os.replace(temp_name, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp_name)
        raise
