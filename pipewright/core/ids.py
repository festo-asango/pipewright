"""Identifiers, hashing and clock helpers."""

from __future__ import annotations

import datetime as _dt
import decimal
import hashlib
import json
import os
import secrets
import time
from typing import Any

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"  # Crockford base32, lower case


def _b32(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        value, rem = divmod(value, 32)
        chars.append(_ALPHABET[rem])
    return "".join(reversed(chars))


def new_id(prefix: str = "") -> str:
    """Sortable unique id: 48-bit millisecond timestamp + 80 random bits."""
    millis = int(time.time() * 1000)
    body = _b32(millis, 10) + _b32(secrets.randbits(80), 16)
    return f"{prefix}{body}"


def new_run_id() -> str:
    return new_id("run_")


def id_timestamp(identifier: str) -> _dt.datetime:
    """Recover the creation time embedded in an id from :func:`new_id`."""
    body = identifier.split("_", 1)[-1][:10]
    millis = 0
    for ch in body:
        millis = millis * 32 + _ALPHABET.index(ch)
    return _dt.datetime.fromtimestamp(millis / 1000, tz=_dt.timezone.utc)


def utcnow() -> _dt.datetime:
    return _dt.datetime.now(tz=_dt.timezone.utc)


def _canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_canonical(v) for v in value), key=repr)
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, float) and value != value:
        return "NaN"
    return value


def stable_hash(value: Any, length: int = 16) -> str:
    """Deterministic content hash of JSON-like data (dict order insensitive)."""
    encoded = json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"), default=repr)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:length]


def file_digest(path: str | os.PathLike[str], algorithm: str = "sha256", chunk_size: int = 1 << 16) -> str:
    digest = hashlib.new(algorithm)
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()
