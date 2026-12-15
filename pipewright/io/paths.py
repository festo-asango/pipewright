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


def is_ignored_name(name: str) -> bool:
    """Whether a file found while expanding a directory should be skipped."""
    return name.startswith((".", "_")) or name.endswith(_IGNORED_SUFFIXES)


def _as_list(spec: PathSpec) -> list[PathLike]:
    if isinstance(spec, (str, os.PathLike)):
        return [spec]
    if isinstance(spec, Sequence):
        items = list(spec)
        if not items:
            raise ConfigError("path list must not be empty")
        for item in items:
            if not isinstance(item, (str, os.PathLike)):
                raise ConfigError(f"invalid path entry {item!r}: expected a string or path")
        return items
    raise ConfigError(f"invalid path {spec!r}: expected a string, path or list of paths")


def list_directory(directory: Path, *, recursive: bool = False) -> list[Path]:
    """Data files inside ``directory`` (hidden and marker files are skipped)."""
    found: list[Path] = []
    walker = os.walk(directory) if recursive else [(str(directory), [], os.listdir(directory))]
    for root, dirs, names in walker:
        dirs[:] = [d for d in dirs if not d.startswith((".", "_"))]
        for name in names:
            candidate = Path(root) / name
            if not is_ignored_name(name) and candidate.is_file():
                found.append(candidate)
    return sorted(found, key=natural_key)


def expand_paths(
    spec: PathSpec,
    ctx: Any = None,
    *,
    recursive: bool = True,
    required: bool = True,
    include_directories: bool = True,
) -> list[Path]:
    """Expand a path, glob pattern or list of them into existing files.

    * Glob patterns are matched with :func:`glob.glob`; ``**`` recurses when
      ``recursive`` is true.  Matches are sorted naturally.
    * Directories expand to the data files they contain (non-recursively)
      when ``include_directories`` is true, otherwise they are rejected.
    * Duplicates are removed while keeping the first occurrence.

    Raises :class:`ConnectorError` when a literal path does not exist or, if
    ``required``, when nothing matches at all.
    """
    results: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        key = path.resolve()
        if key not in seen:
            seen.add(key)
            results.append(path)

    for entry in _as_list(spec):
        resolved = resolve_path(entry, ctx)
        if has_glob(resolved):
            matches = [Path(m) for m in glob.glob(str(resolved), recursive=recursive)]
            for match in sorted(matches, key=natural_key):
                if match.is_file() and not is_ignored_name(match.name):
                    add(match)
                elif match.is_dir() and include_directories:
                    for child in list_directory(match):
                        add(child)
            continue
        if resolved.is_dir():
            if not include_directories:
                raise ConnectorError(f"expected a file but {resolved} is a directory", details={"path": str(resolved)})
            for child in list_directory(resolved):
                add(child)
        elif resolved.exists():
            add(resolved)
        else:
            raise ConnectorError(f"file not found: {resolved}", details={"path": str(resolved)})
    if required and not results:
        raise ConnectorError(f"no files match {spec!r}", details={"path": str(spec)})
    return results


def describe_spec(spec: PathSpec) -> str:
    """Human readable rendering of a path specification for messages."""
    if isinstance(spec, (str, os.PathLike)):
        return os.fspath(spec)
    return ", ".join(os.fspath(item) for item in spec)


def source_label(path: Path, style: str = "path", base: Path | None = None) -> str:
    """Value stored in a source-file column for ``path``.

    ``style`` is ``"path"`` (as resolved), ``"name"`` (file name only),
    ``"stem"`` (name without any extension) or ``"relative"`` (relative to
    ``base`` or the current directory).
    """
    if style == "path":
        return str(path)
    if style == "name":
        return path.name
    if style == "stem":
        return path.name.split(".", 1)[0]
    if style == "relative":
        try:
            return str(path.relative_to(base or Path.cwd()))
        except ValueError:
            return str(path)
    raise ConfigError(f"unknown source file style {style!r}; expected path, name, stem or relative")


class WriteMode(str, enum.Enum):
    """What a sink does when its target already exists."""

    OVERWRITE = "overwrite"
    APPEND = "append"
    ERROR = "error"
    IGNORE = "ignore"

    @classmethod
    def parse(cls, value: "str | WriteMode") -> "WriteMode":
        """Resolve a mode name, accepting aliases such as ``w``, ``a`` or ``fail``."""
        if isinstance(value, WriteMode):
            return value
        key = str(value).strip().lower().replace("-", "_")
        mode = _MODE_ALIASES.get(key)
        if mode is None:
            allowed = ", ".join(m.value for m in cls)
            raise ConfigError(f"unknown write mode {value!r}; expected one of {allowed}", details={"mode": value})
        return mode


_MODE_ALIASES: dict[str, WriteMode] = {
    "overwrite": WriteMode.OVERWRITE,
    "w": WriteMode.OVERWRITE,
    "replace": WriteMode.OVERWRITE,
    "truncate": WriteMode.OVERWRITE,
    "append": WriteMode.APPEND,
    "a": WriteMode.APPEND,
    "error": WriteMode.ERROR,
    "x": WriteMode.ERROR,
    "fail": WriteMode.ERROR,
    "error_if_exists": WriteMode.ERROR,
    "errorifexists": WriteMode.ERROR,
    "ignore": WriteMode.IGNORE,
    "skip": WriteMode.IGNORE,
}


def prepare_target(path: Path, mode: WriteMode) -> bool:
    """Check ``path`` against ``mode`` and create missing parent directories.

    Returns ``False`` when the write should be skipped (``ignore`` mode and the
    target exists).  Raises :class:`ConnectorError` in ``error`` mode when the
    target exists, or when the target is a directory.
    """
    if path.is_dir():
        raise ConnectorError(f"cannot write to {path}: it is a directory", details={"path": str(path)})
    if path.exists():
        if mode is WriteMode.ERROR:
            raise ConnectorError(f"target already exists: {path}", details={"path": str(path), "mode": mode.value})
        if mode is WriteMode.IGNORE:
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    return True


def will_append(path: Path, mode: WriteMode) -> bool:
    """True when writing in ``mode`` continues an existing, non-empty file."""
    return mode is WriteMode.APPEND and path.is_file() and path.stat().st_size > 0


def common_parent(paths: Iterable[Path]) -> Path | None:
    """Deepest directory containing every path, or ``None`` for no paths."""
    items = [p.resolve() for p in paths]
    if not items:
        return None
    try:
        return Path(os.path.commonpath([str(p.parent) for p in items]))
    except ValueError:
        return None
