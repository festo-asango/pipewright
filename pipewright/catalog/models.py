"""Record types stored in the catalog and their (de)serialisation helpers."""

from __future__ import annotations

import dataclasses
import datetime as _dt
import enum
import json
from typing import Any, Mapping

from ..core.errors import CatalogError
from ..core.schema import Schema

UTC = _dt.timezone.utc


def to_timestamp(value: _dt.datetime | str | None) -> str | None:
    """Normalise a datetime (or ISO text) to an ISO-8601 UTC string.

    Naive datetimes are taken to be UTC.  Strings are parsed and re-rendered
    so that lexical order equals chronological order in SQL comparisons.
    """
    if value is None:
        return None
    if isinstance(value, str):
        value = from_timestamp(value)
        assert value is not None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def from_timestamp(text: str | None) -> _dt.datetime | None:
    if text is None or text == "":
        return None
    raw = text.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        value = _dt.datetime.fromisoformat(raw)
    except ValueError:
        raise CatalogError(f"invalid timestamp {text!r}; expected ISO-8601", details={"value": text}) from None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def dumps(value: Any) -> str | None:
    """JSON-encode for a TEXT column (``None`` stays ``NULL``)."""
    if value is None:
        return None
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def loads(text: str | None, default: Any = None) -> Any:
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise CatalogError(f"corrupt JSON value in catalog: {exc.msg}", details={"value": text[:80]}) from exc


def _iso(value: _dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


class RunStatus(str, enum.Enum):
    """Lifecycle state of a pipeline run or of one of its steps."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"

    @property
    def is_terminal(self) -> bool:
        return self not in (RunStatus.PENDING, RunStatus.RUNNING)

    @classmethod
    def parse(cls, value: "RunStatus | str") -> "RunStatus":
        if isinstance(value, cls):
            return value
        key = str(value).strip().lower()
        aliases = {"ok": "success", "succeeded": "success", "error": "failed", "failure": "failed", "canceled": "cancelled"}
        key = aliases.get(key, key)
        try:
            return cls(key)
        except ValueError:
            allowed = ", ".join(m.value for m in cls)
            raise CatalogError(f"unknown run status {value!r}; expected one of {allowed}") from None
