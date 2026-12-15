"""Transparent compression for file connectors.

The codec is chosen from the file extension (``.gz``, ``.bz2``, ``.xz``,
``.zip``), from an explicit option, or by sniffing the first bytes of an
existing file.  Zip archives are supported when they contain a single data
member (or when the member is named explicitly).
"""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import zipfile
from pathlib import Path
from typing import IO, Any, BinaryIO

from ..core.errors import ConfigError, ConnectorError

NONE = "none"
GZIP = "gzip"
BZ2 = "bz2"
XZ = "xz"
ZIP = "zip"

#: Every supported codec name.
COMPRESSIONS: tuple[str, ...] = (NONE, GZIP, BZ2, XZ, ZIP)

_EXTENSIONS: dict[str, str] = {
    ".gz": GZIP,
    ".gzip": GZIP,
    ".bz2": BZ2,
    ".bz": BZ2,
    ".xz": XZ,
    ".lzma": XZ,
    ".zip": ZIP,
}

_SUFFIXES: dict[str, str] = {GZIP: ".gz", BZ2: ".bz2", XZ: ".xz", ZIP: ".zip", NONE: ""}

_ALIASES: dict[str, str] = {
    "none": NONE,
    "": NONE,
    "uncompressed": NONE,
    "gz": GZIP,
    "gzip": GZIP,
    "bz2": BZ2,
    "bzip2": BZ2,
    "xz": XZ,
    "lzma": XZ,
    "zip": ZIP,
}

_INFER = frozenset({"infer", "auto", "detect"})

_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x1f\x8b", GZIP),
    (b"BZh", BZ2),
    (b"\xfd7zXZ\x00", XZ),
    (b"PK\x03\x04", ZIP),
)


def normalize_compression(name: str | None) -> str | None:
    """Canonical codec name, or ``None`` meaning "infer from the path".

    Raises :class:`ConfigError` for unknown names.
    """
    if name is None:
        return None
    key = str(name).strip().lower()
    if key in _INFER:
        return None
    try:
        return _ALIASES[key]
    except KeyError:
        allowed = ", ".join(COMPRESSIONS)
        raise ConfigError(f"unknown compression {name!r}; expected infer or one of {allowed}") from None
