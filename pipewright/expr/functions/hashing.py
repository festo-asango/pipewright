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


@scalar("sha256", "value:any", returns=DataType.STRING, category="hash", aliases=("sha2",))
def sha256(value: Any) -> str:
    """Hexadecimal SHA-256 digest."""
    return _digest("sha256", value)


@scalar("sha512", "value:any", returns=DataType.STRING, category="hash")
def sha512(value: Any) -> str:
    """Hexadecimal SHA-512 digest."""
    return _digest("sha512", value)


@scalar("crc32", "value:any", returns=DataType.INT, category="hash")
def crc32(value: Any) -> int:
    """Unsigned CRC-32 checksum."""
    return zlib.crc32(encode(value)) & 0xFFFFFFFF


@scalar(
    "hash",
    "value:any",
    "more:any...",
    returns=DataType.INT,
    category="hash",
    propagate_nulls=False,
    aliases=("fingerprint",),
)
def hash_(value: Any, *more: Any) -> int:
    """Stable signed 64-bit hash of one or more values (nulls included), e.g. for bucketing."""
    payload = encode([value, *more]) if more else encode(value)
    digest = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@scalar("to_base64", "value:any", returns=DataType.STRING, category="hash", aliases=("base64_encode",))
def to_base64(value: Any) -> str:
    """Standard base64 encoding of the value's bytes (UTF-8 for text)."""
    return base64.b64encode(encode(value)).decode("ascii")


@scalar("from_base64", "text:string", "as_text:bool?", returns=DataType.ANY, category="hash", aliases=("base64_decode",))
def from_base64(text: Any, as_text: Any = True) -> Any:
    """Decode base64 text; returns a string (UTF-8) unless ``as_text`` is false, then bytes."""
    try:
        raw = base64.b64decode(str(text).strip(), validate=True)
    except (binascii.Error, ValueError):
        raise ExpressionError(f"from_base64(): {text!r} is not valid base64") from None
    if not as_text:
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ExpressionError("from_base64(): decoded bytes are not UTF-8 text; pass false to get bytes") from None


@scalar("to_hex", "value:any", returns=DataType.STRING, category="hash", aliases=("hex",))
def to_hex(value: Any) -> str:
    """Hexadecimal form: integers in base 16 (``to_hex(255)`` is ``'ff'``), other values byte-wise."""
    if isinstance(value, int) and not isinstance(value, bool):
        return format(value, "x") if value >= 0 else "-" + format(-value, "x")
    return encode(value).hex()
