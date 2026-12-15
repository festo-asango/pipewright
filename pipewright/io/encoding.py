"""Text encoding handling: validation, byte-order marks and detection.

Readers honour a byte-order mark when one is present (it is stronger evidence
than a configured default) and strip it so it never leaks into the first
column name.  ``encoding="auto"`` additionally guesses between UTF-8 and a
single-byte fallback by test-decoding a sample.
"""

from __future__ import annotations

import codecs
import io
import sys
from typing import Any, BinaryIO

from ..core.errors import ConfigError

AUTO = "auto"

#: Ordered so that the UTF-32 LE mark is tested before UTF-16 LE (it shares the prefix).
_BOMS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)

_UNICODE_FAMILIES = frozenset({"utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"})
_ERROR_HANDLERS = frozenset({"strict", "ignore", "replace", "backslashreplace", "surrogateescape", "xmlcharrefreplace"})
_SAMPLE_SIZE = 1 << 16


def normalize_encoding(name: str) -> str:
    """Canonical codec name (``UTF8`` -> ``utf-8``); ``auto`` passes through.

    Raises :class:`ConfigError` for unknown encodings.
    """
    key = str(name).strip()
    if key.lower() == AUTO:
        return AUTO
    try:
        return codecs.lookup(key).name
    except LookupError:
        raise ConfigError(f"unknown text encoding {name!r}", details={"encoding": name}) from None


def validate_errors(handler: str) -> str:
    """Check a codec error handler name such as ``strict`` or ``replace``."""
    if handler not in _ERROR_HANDLERS:
        try:
            codecs.lookup_error(handler)
        except LookupError:
            allowed = ", ".join(sorted(_ERROR_HANDLERS))
            raise ConfigError(f"unknown encoding error handler {handler!r}; expected one of {allowed}") from None
    return handler


def detect_bom(prefix: bytes) -> tuple[str | None, int]:
    """Return ``(encoding, bom_length)`` for a byte-order mark at the start of ``prefix``."""
    for bom, encoding in _BOMS:
        if prefix.startswith(bom):
            return encoding, len(bom)
    return None, 0


def guess_encoding(sample: bytes, fallback: str = "cp1252") -> str:
    """Best-effort guess: BOM, then UTF-8 if the sample decodes, else ``fallback``.

    The sample may end in the middle of a multi-byte sequence, so it is
    decoded incrementally without signalling the final chunk.
    """
    bom_encoding, _ = detect_bom(sample)
    if bom_encoding:
        return bom_encoding
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        decoder.decode(sample, final=False)
        return "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        sample.decode(fallback)
        return fallback
    except UnicodeDecodeError:
        return "latin-1"
