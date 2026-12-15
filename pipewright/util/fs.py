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


@contextlib.contextmanager
def temp_directory(prefix: str = "pipewright-", *, cleanup: bool = True) -> Iterator[Path]:
    """Create a temporary directory and remove it recursively afterwards (unless ``cleanup=False``)."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield path
    finally:
        if cleanup:
            shutil.rmtree(path, ignore_errors=True)


class FileLock:
    """Advisory inter-process lock tied to ``path``, re-entrant within one object.

    With ``fcntl`` the lock file is ``flock``-ed and the operating system
    releases it if the process dies.  Otherwise the lock is the existence of
    the file, created with ``O_EXCL``; ``stale_after`` seconds lets a later
    process break a lock left behind by a crashed one.
    """

    def __init__(self, path: PathLike, *, timeout: float | None = None, poll_interval: float = 0.05,
                 stale_after: float | None = None, use_fcntl: bool | None = None) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self.poll_interval = poll_interval
        self.stale_after = stale_after
        self.use_fcntl = (fcntl is not None) if use_fcntl is None else use_fcntl
        if self.use_fcntl and fcntl is None:
            raise ConfigError("fcntl locking is not available on this platform")
        self._fd: int | None = None
        self._depth = 0
        self._guard = threading.Lock()

    @property
    def locked(self) -> bool:
        """True while this object holds the lock."""
        return self._depth > 0

    def acquire(self, timeout: float | None = None) -> "FileLock":
        """Acquire the lock, waiting up to ``timeout`` seconds (``None`` waits forever)."""
        timeout = self.timeout if timeout is None else timeout
        with self._guard:
            if self._depth:
                self._depth += 1
                return self
        deadline = None if timeout is None else time.monotonic() + timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while not self._try_acquire():
            if deadline is not None and time.monotonic() >= deadline:
                raise LockTimeout(str(self.path), float(timeout or 0))
            time.sleep(self.poll_interval)
        with self._guard:
            self._depth = 1
        return self

    def _try_acquire(self) -> bool:
        if self.use_fcntl:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, PermissionError):
                os.close(fd)
                return False
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode())
            self._fd = fd
            return True
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            if self.stale_after is not None:
                with contextlib.suppress(FileNotFoundError):
                    if time.time() - self.path.stat().st_mtime > self.stale_after:
                        self.path.unlink()
            return False
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True

    def release(self) -> None:
        """Release one level of the lock; the file lock is dropped at depth zero."""
        with self._guard:
            if self._depth == 0:
                raise ConfigError(f"lock {str(self.path)!r} is not held")
            self._depth -= 1
            if self._depth:
                return
        if not self.use_fcntl:
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()
        elif self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, *exc: Any) -> None:
        self.release()


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a glob to a regex over ``/``-separated relative paths.

    ``*`` and ``?`` never cross ``/``; ``**`` as a whole path segment matches
    zero or more directories; ``[abc]`` and ``[!abc]`` are character classes.
    """
    out: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        segment_start = i == 0 or pattern[i - 1] == "/"
        if pattern.startswith("**/", i) and segment_start:
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i) and segment_start and i + 2 == n:
            out.append(".*")
            break
        if ch == "*":
            out.append("[^/]*")
            while i < n and pattern[i] == "*":
                i += 1
            continue
        if ch == "?":
            out.append("[^/]")
        elif ch == "[" and (end := pattern.find("]", i + 2)) != -1:
            body = pattern[i + 1 : end]
            out.append("[" + ("^" + body[1:] if body.startswith("!") else body).replace("\\", "\\\\") + "]")
            i = end
        else:
            out.append(re.escape(ch))
        i += 1
    return re.compile("".join(out) + r"\Z")
