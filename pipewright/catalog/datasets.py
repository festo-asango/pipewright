"""Dataset registry: registration, metadata updates, tags and versions."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..core.errors import CatalogError, DuplicateError, NotFoundError
from ..core.ids import utcnow
from ..core.schema import Schema
from ..core.table import Table
from ..core.types import compare_values
from .database import CatalogDatabase
from .models import DatasetRecord, DatasetVersion, dumps, to_timestamp

_UNSET: Any = object()
_TAG_SEPARATOR = "\x1f"
_ORDERINGS = {
    "name": "d.name COLLATE NOCASE",
    "created": "d.created_at",
    "updated": "d.updated_at DESC",
}

_SELECT = (
    "SELECT d.*, (SELECT group_concat(tag, char(31)) FROM "
    "(SELECT tag FROM dataset_tags t WHERE t.dataset_id = d.id ORDER BY tag)) AS tag_list "
    "FROM datasets d"
)

_VERSION_SELECT = (
    "SELECT v.*, d.name AS dataset FROM dataset_versions v JOIN datasets d ON d.id = v.dataset_id"
)


def normalize_tag(tag: str) -> str:
    """Tags are case-insensitive single tokens: ``" PII "`` -> ``"pii"``."""
    cleaned = str(tag).strip().lower()
    if not cleaned or any(ch.isspace() for ch in cleaned) or "," in cleaned:
        raise CatalogError(f"invalid tag {tag!r}; tags must be single words without commas", details={"tag": tag})
    return cleaned


def _coerce_schema(schema: Schema | Mapping[str, Any] | Sequence[Any] | None) -> Schema | None:
    if schema is None or isinstance(schema, Schema):
        return schema
    return Schema.from_dict(schema)


def _check_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise CatalogError("dataset name must be a non-empty string", details={"name": name})
    if name != name.strip():
        raise CatalogError(f"dataset name {name!r} has leading or trailing whitespace", details={"name": name})
    if len(name) > 255:
        raise CatalogError("dataset name is longer than 255 characters", details={"name": name[:40]})
    return name


def table_fingerprint(table: Table) -> str:
    """Order-sensitive SHA-256 of a table's schema and rows (hex digest)."""
    digest = hashlib.sha256()
    digest.update(json.dumps(table.schema.to_dict(), sort_keys=True).encode("utf-8"))
    for row in table:
        digest.update(json.dumps([row[c] for c in table.columns], default=str, separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()
