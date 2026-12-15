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


def extension_map() -> dict[str, str]:
    """Copy of the extension-to-format table."""
    with _lock:
        return dict(_EXTENSIONS)


def format_from_extension(path: str | os.PathLike) -> str | None:
    """Format implied by the extension of ``path``, ignoring compression suffixes."""
    stripped, _ = split_compression_suffix(Path(os.fspath(path)))
    with _lock:
        return _EXTENSIONS.get(stripped.suffix.lower())


def is_partitioned_dir(path: Path) -> bool:
    """True if ``path`` is a directory with ``key=value`` sub-directories."""
    if not path.is_dir():
        return False
    return any(child.is_dir() and _PARTITION_DIR_RE.match(child.name) for child in path.iterdir())


def sniff_format(sample: bytes) -> str | None:
    """Guess a format from the first bytes of a file (after decompression).

    Recognises SQLite databases, JSON documents, JSON Lines, XML, HTML,
    Markdown tables and delimited text; returns ``None`` for binary data.
    """
    if sample.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    if b"\x00" in sample[:1024] and not sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return None
    text = sample.decode("utf-8", errors="replace").lstrip("﻿ \t\r\n")
    if not text:
        return None
    lowered = text[:512].lower()
    if text.startswith("["):
        return "json"
    if text.startswith("{"):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        complete = lines[:-1] if len(lines) > 1 else lines
        if len(lines) > 1 and all(line.startswith("{") and line.endswith("}") for line in complete):
            return "jsonl"
        return "json"
    if lowered.startswith(("<!doctype html", "<html")) or "<table" in lowered:
        return "html"
    if text.startswith("<"):
        return "xml"
    lines = text.splitlines()
    first = lines[0]
    second = lines[1] if len(lines) > 1 else ""
    if first.startswith("|") or _MD_SEPARATOR_RE.match(second):
        return "markdown"
    if "\t" in first:
        return "tsv"
    if first.count("|") >= 2 and first.count("|") > first.count(","):
        return "psv"
    return "csv"


def sniff_file_format(path: Path) -> str | None:
    """Read the beginning of ``path`` (decompressing if needed) and sniff it."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(_SNIFF_BYTES)
    except OSError:
        return None
    codec = sniff_compression(head)
    if codec != NONE:
        try:
            with open_binary_reader(path, codec) as stream:
                head = stream.read(_SNIFF_BYTES)
        except (ConnectorError, OSError, EOFError):
            return None
    return sniff_format(head)


def detect_format(path: Any, *, for_writing: bool = False) -> str:
    """Determine the format name for ``path``.

    Raises :class:`ConnectorError` when the format cannot be determined; pass
    ``format=...`` explicitly in that case.
    """
    if is_url(path):
        return "http"
    if isinstance(path, (list, tuple)):
        if not path:
            raise ConfigError("cannot detect the format of an empty path list")
        formats = {detect_format(item, for_writing=for_writing) for item in path}
        if len(formats) > 1:
            raise ConnectorError(f"paths mix several formats: {', '.join(sorted(formats))}")
        return formats.pop()
    raw = os.fspath(path)
    fmt = format_from_extension(raw)
    if fmt is not None:
        return fmt
    candidate = Path(raw).expanduser()
    if not for_writing:
        if has_glob(raw):
            files = [Path(m) for m in glob.glob(str(candidate), recursive=True) if Path(m).is_file()]
            if files:
                return detect_format(sorted(files, key=natural_key)[0])
        elif is_partitioned_dir(candidate):
            return "partitioned"
        elif candidate.is_file():
            sniffed = sniff_file_format(candidate)
            if sniffed is not None:
                return sniffed
    elif candidate.is_dir() or raw.endswith(("/", os.sep)):
        return "partitioned"
    raise ConnectorError(
        f"cannot determine the format of {raw!r}; pass format=... explicitly",
        details={"path": raw, "known_extensions": sorted(extension_map())},
    )


def _instantiate(registry: Any, kind: str, fmt: str, path: Any, options: dict[str, Any]) -> Any:
    try:
        cls = registry.get(fmt)
    except NotFoundError as exc:
        raise ConnectorError(f"no {kind} for format {fmt!r}: {exc.message}", details={"format": fmt}) from exc
    option = getattr(cls, "path_option", "path")
    if path is not None:
        if option in options:
            raise ConfigError(f"{kind} path given twice (as argument and as option {option!r})")
        options = {option: path, **options}
    return cls.from_options(options)


def open_source(path: Any = None, format: str | None = None, **options: Any) -> Source:
    """Create a source for ``path``, choosing the connector by format.

    ``open_source("sales.csv.gz", delimiter=";")`` returns a configured
    :class:`~pipewright.io.csv_source.CsvSource`; other keyword arguments are
    connector options.  Connectors without a path (``memory``, ``inline``)
    need ``format``.
    """
    if format is None:
        if path is None:
            raise ConfigError("open_source needs a path or an explicit format")
        format = detect_format(path)
    return _instantiate(SOURCES, "source", format, path, dict(options))


def open_sink(path: Any = None, format: str | None = None, **options: Any) -> Sink:
    """Create a sink for ``path``, choosing the connector by format."""
    if format is None:
        if path is None:
            raise ConfigError("open_sink needs a path or an explicit format")
        format = detect_format(path, for_writing=True)
    return _instantiate(SINKS, "sink", format, path, dict(options))


def read_table(path: Any, format: str | None = None, ctx: Any = None, **options: Any) -> Any:
    """Shortcut: ``open_source(path, format, **options).read(ctx)``."""
    return open_source(path, format, **options).read(ctx)


def write_table(table: Any, path: Any, format: str | None = None, ctx: Any = None, **options: Any) -> Any:
    """Shortcut: ``open_sink(path, format, **options).write(table, ctx)``."""
    return open_sink(path, format, **options).write(table, ctx)


def available_formats() -> dict[str, dict[str, Any]]:
    """Registered formats with their aliases, directions and extensions."""
    names = set(SOURCES.names()) | set(SINKS.names())
    extensions = extension_map()
    result: dict[str, dict[str, Any]] = {}
    for name in sorted(names):
        aliases = set()
        if name in SOURCES:
            aliases.update(SOURCES.aliases_of(name))
        if name in SINKS:
            aliases.update(SINKS.aliases_of(name))
        result[name] = {
            "source": name in SOURCES,
            "sink": name in SINKS,
            "aliases": sorted(aliases),
            "extensions": sorted(ext for ext, fmt in extensions.items() if fmt == name),
        }
    return result
