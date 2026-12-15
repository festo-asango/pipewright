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
