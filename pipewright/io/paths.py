"""Path resolution, globbing and write modes shared by file connectors.

Connectors accept paths as plain strings, :class:`pathlib.Path` objects, glob
patterns (``data/*.csv``, ``logs/**/*.jsonl``) or lists mixing all of these.
Relative paths are resolved against the run's working directory when a
:class:`~pipewright.core.context.RunContext` is available.
"""

from __future__ import annotations

import enum
import glob
import os
import re
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..core.errors import ConfigError, ConnectorError

PathLike = str | os.PathLike
PathSpec = PathLike | Sequence[PathLike]

_GLOB_CHARS = frozenset("*?[")
_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_NATURAL_RE = re.compile(r"(\d+)")

#: Files skipped when a directory is expanded: hidden files, markers such as
#: ``_SUCCESS`` and schema sidecars written next to data files.
_IGNORED_SUFFIXES = (".schema.json", ".tmp", ".crc")


def is_url(path: Any) -> bool:
    """True if ``path`` looks like a URL (``scheme://...``) rather than a file."""
    return isinstance(path, str) and bool(_URL_RE.match(path)) and not path.startswith("file://")


def resolve_path(path: PathLike, ctx: Any = None) -> Path:
    """Expand ``~`` and resolve a relative path against the run's working directory.

    Without a context (or with one lacking ``resolve_path``) relative paths are
    left relative to the process's current directory.
    """
    raw = os.fspath(path)
    if not raw or not str(raw).strip():
        raise ConfigError("path must not be empty")
    if isinstance(raw, str) and raw.startswith("file://"):
        raw = raw[len("file://"):]
    resolver = getattr(ctx, "resolve_path", None)
    if callable(resolver):
        return Path(resolver(raw))
    return Path(raw).expanduser()


def has_glob(path: PathLike) -> bool:
    """True if the path contains glob metacharacters (``*``, ``?`` or ``[``)."""
    return any(ch in _GLOB_CHARS for ch in os.fspath(path))


def natural_key(path: Path | str) -> tuple:
    """Sort key ordering ``part2`` before ``part10``."""
    text = str(path)
    return tuple(int(part) if part.isdigit() else part.lower() for part in _NATURAL_RE.split(text))
