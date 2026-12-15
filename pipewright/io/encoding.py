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


def ensure_peekable(stream: Any) -> Any:
    """Return a stream with a ``peek`` method, wrapping ``stream`` if needed."""
    if hasattr(stream, "peek"):
        return stream
    if hasattr(stream, "readinto") and hasattr(stream, "readable"):
        return io.BufferedReader(stream)
    return io.BufferedReader(io.BytesIO(stream.read()))  # type: ignore[arg-type]


def _peek(stream: Any, size: int) -> bytes:
    """Up to ``size`` upcoming bytes without consuming them (may return fewer)."""
    return stream.peek(size)[:size]


def open_text_reader(
    binary: BinaryIO,
    encoding: str = "utf-8",
    *,
    errors: str = "strict",
    newline: str | None = "",
    fallback: str = "cp1252",
) -> io.TextIOWrapper:
    """Wrap a binary stream for reading text.

    A byte-order mark overrides ``encoding`` and is consumed.  With
    ``encoding="auto"`` the codec is guessed from a sample of the stream.
    """
    encoding = normalize_encoding(encoding)
    validate_errors(errors)
    stream = ensure_peekable(binary)
    prefix = _peek(stream, 4)
    bom_encoding, bom_length = detect_bom(prefix)
    if bom_encoding is not None:
        stream.read(bom_length)
        encoding = bom_encoding
    elif encoding == AUTO:
        encoding = guess_encoding(_peek(stream, _SAMPLE_SIZE), fallback)
    elif encoding == "utf-8-sig":
        encoding = "utf-8"
    return io.TextIOWrapper(stream, encoding=encoding, errors=errors, newline=newline)


def writer_encoding(encoding: str, *, bom: bool = False, appending: bool = False) -> str:
    """Codec to use when writing text.

    ``bom=True`` writes a byte-order mark for UTF encodings.  When appending to
    an existing file no mark is written, because it would end up in the
    middle of the file; UTF-16/32 then use the platform's byte order, which
    is the order Python wrote the original mark in.
    """
    name = normalize_encoding(encoding)
    if name == AUTO:
        name = "utf-8"
    if name == "utf-8-sig":
        bom, name = True, "utf-8"
    if name not in _UNICODE_FAMILIES:
        if bom:
            raise ConfigError(f"a byte-order mark cannot be written for encoding {name!r}")
        return name
    endian = "le" if sys.byteorder == "little" else "be"
    if appending:
        if name in ("utf-16", "utf-32"):
            return f"{name}-{endian}"
        return name
    if bom and name == "utf-8":
        return "utf-8-sig"
    if bom and name in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
        # Explicit-endian codecs never emit a mark; the generic ones do, in native order.
        generic, order = name.rsplit("-", 1)
        if order != endian:
            raise ConfigError(f"cannot write a byte-order mark for {name} on a {sys.byteorder}-endian platform")
        return generic
    return name


def is_unicode(encoding: str) -> bool:
    """True for UTF-8/16/32 codecs, which can represent every character."""
    name = normalize_encoding(encoding)
    return name == AUTO or name in _UNICODE_FAMILIES
