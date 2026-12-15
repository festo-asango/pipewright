"""Hash and encoding functions: ``md5``, ``sha1``, ``sha256``, ``sha512``,
``crc32``, ``hash``, ``to_base64``/``from_base64`` and ``to_hex``.

Strings are hashed as UTF-8, bytes as-is and every other value through a
canonical JSON encoding, so the digests are stable across processes and
platforms (unlike Python's built-in ``hash``).
"""

from __future__ import annotations

import base64
import binascii
import datetime as _dt
import decimal
import hashlib
import json
import zlib
from typing import Any

from ...core.errors import ExpressionError
from ...core.types import DataType
from .base import scalar


def _canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return value


def encode(value: Any) -> bytes:
    """Stable byte encoding of a value for hashing."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _digest(algorithm: str, value: Any) -> str:
    return hashlib.new(algorithm, encode(value)).hexdigest()


@scalar("md5", "value:any", returns=DataType.STRING, category="hash")
def md5(value: Any) -> str:
    """Hexadecimal MD5 digest (for fingerprinting, not security)."""
    return _digest("md5", value)


@scalar("sha1", "value:any", returns=DataType.STRING, category="hash")
def sha1(value: Any) -> str:
    """Hexadecimal SHA-1 digest."""
    return _digest("sha1", value)
