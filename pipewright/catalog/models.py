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


def _duration(start: _dt.datetime | None, end: _dt.datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return (end - start).total_seconds()


@dataclasses.dataclass
class DatasetRecord:
    """A registered dataset: where it lives, its format, schema and metadata."""

    name: str
    location: str = ""
    format: str = ""
    schema: Schema | None = None
    tags: tuple[str, ...] = ()
    owner: str = ""
    description: str = ""
    properties: dict[str, Any] = dataclasses.field(default_factory=dict)
    created_at: _dt.datetime | None = None
    updated_at: _dt.datetime | None = None
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "location": self.location,
            "format": self.format,
            "schema": self.schema.to_dict() if self.schema is not None else None,
            "tags": list(self.tags),
            "owner": self.owner,
            "description": self.description,
            "properties": dict(self.properties),
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
        }

    @classmethod
    def from_row(cls, row: Mapping[str, Any], tags: tuple[str, ...] = ()) -> "DatasetRecord":
        schema_data = loads(row["schema_json"])
        return cls(
            id=row["id"],
            name=row["name"],
            location=row["location"] or "",
            format=row["format"] or "",
            schema=Schema.from_dict(schema_data) if schema_data is not None else None,
            tags=tags,
            owner=row["owner"] or "",
            description=row["description"] or "",
            properties=loads(row["properties_json"], {}),
            created_at=from_timestamp(row["created_at"]),
            updated_at=from_timestamp(row["updated_at"]),
        )


@dataclasses.dataclass
class DatasetVersion:
    """A snapshot of a dataset's content at one point in time."""

    dataset: str
    version: int
    row_count: int | None = None
    content_hash: str | None = None
    column_stats: dict[str, Any] = dataclasses.field(default_factory=dict)
    schema: Schema | None = None
    run_id: str | None = None
    created_at: _dt.datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset,
            "version": self.version,
            "row_count": self.row_count,
            "content_hash": self.content_hash,
            "column_stats": dict(self.column_stats),
            "schema": self.schema.to_dict() if self.schema is not None else None,
            "run_id": self.run_id,
            "created_at": _iso(self.created_at),
        }

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "DatasetVersion":
        schema_data = loads(row["schema_json"])
        return cls(
            dataset=row["dataset"],
            version=row["version"],
            row_count=row["row_count"],
            content_hash=row["content_hash"],
            column_stats=loads(row["column_stats_json"], {}),
            schema=Schema.from_dict(schema_data) if schema_data is not None else None,
            run_id=row["run_id"],
            created_at=from_timestamp(row["created_at"]),
        )


@dataclasses.dataclass
class RunRecord:
    """One execution of a pipeline."""

    run_id: str
    pipeline: str
    status: RunStatus = RunStatus.RUNNING
    params: dict[str, Any] = dataclasses.field(default_factory=dict)
    metrics: dict[str, Any] = dataclasses.field(default_factory=dict)
    error: str | None = None
    started_at: _dt.datetime | None = None
    finished_at: _dt.datetime | None = None

    @property
    def duration(self) -> float | None:
        return _duration(self.started_at, self.finished_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "pipeline": self.pipeline,
            "status": self.status.value,
            "params": dict(self.params),
            "metrics": dict(self.metrics),
            "error": self.error,
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
            "duration": self.duration,
        }

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "RunRecord":
        return cls(
            run_id=row["run_id"],
            pipeline=row["pipeline"],
            status=RunStatus.parse(row["status"]),
            params=loads(row["params_json"], {}),
            metrics=loads(row["metrics_json"], {}),
            error=row["error"],
            started_at=from_timestamp(row["started_at"]),
            finished_at=from_timestamp(row["finished_at"]),
        )


@dataclasses.dataclass
class StepRunRecord:
    """One step inside a pipeline run."""

    run_id: str
    step: str
    status: RunStatus = RunStatus.RUNNING
    started_at: _dt.datetime | None = None
    finished_at: _dt.datetime | None = None
    error: str | None = None
    metrics: dict[str, Any] = dataclasses.field(default_factory=dict)
    rows_in: int | None = None
    rows_out: int | None = None
    attempts: int = 1

    @property
    def duration(self) -> float | None:
        return _duration(self.started_at, self.finished_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "step": self.step,
            "status": self.status.value,
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
            "error": self.error,
            "metrics": dict(self.metrics),
            "rows_in": self.rows_in,
            "rows_out": self.rows_out,
            "attempts": self.attempts,
            "duration": self.duration,
        }

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "StepRunRecord":
        return cls(
            run_id=row["run_id"],
            step=row["step"],
            status=RunStatus.parse(row["status"]),
            started_at=from_timestamp(row["started_at"]),
            finished_at=from_timestamp(row["finished_at"]),
            error=row["error"],
            metrics=loads(row["metrics_json"], {}),
            rows_in=row["rows_in"],
            rows_out=row["rows_out"],
            attempts=row["attempts"] or 1,
        )


@dataclasses.dataclass(frozen=True)
class LineageEdge:
    """``source`` dataset was read by ``step`` which wrote ``target``."""

    source: str
    step: str
    target: str
    pipeline: str = ""
    run_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)
