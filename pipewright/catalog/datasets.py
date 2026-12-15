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


def column_stats(table: Table) -> dict[str, dict[str, Any]]:
    """Null count, distinct count and min/max per column (JSON friendly)."""
    stats: dict[str, dict[str, Any]] = {}
    for name in table.columns:
        values = table.column(name)
        present = [v for v in values if v is not None]
        entry: dict[str, Any] = {"nulls": len(values) - len(present)}
        try:
            entry["distinct"] = len(set(present))
        except TypeError:
            entry["distinct"] = len({json.dumps(v, sort_keys=True, default=str) for v in present})
        try:
            ordered = sorted(present, key=_SortKey)
        except TypeError:
            ordered = []
        if ordered:
            entry["min"] = _jsonable(ordered[0])
            entry["max"] = _jsonable(ordered[-1])
        stats[name] = entry
    return stats


class _SortKey:
    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __lt__(self, other: "_SortKey") -> bool:
        return compare_values(self.value, other.value) < 0


def _jsonable(value: Any) -> Any:
    return value if isinstance(value, (str, int, float, bool)) else str(value)


class DatasetStore:
    """CRUD for datasets plus tags and version snapshots."""

    def __init__(self, db: CatalogDatabase, *, clock: Callable[[], _dt.datetime] = utcnow) -> None:
        self.db = db
        self.clock = clock

    # -- lookups -------------------------------------------------------------------

    def _record(self, row: Any) -> DatasetRecord:
        tags = tuple(sorted(row["tag_list"].split(_TAG_SEPARATOR))) if row["tag_list"] else ()
        return DatasetRecord.from_row(row, tags)

    def select(self, where: str = "", params: Sequence[Any] = ()) -> list[DatasetRecord]:
        """Records for a raw ``WHERE`` clause over the alias ``d`` (tags included)."""
        return [self._record(row) for row in self.db.query(f"{_SELECT}{where}", params)]

    def find(self, name: str) -> DatasetRecord | None:
        row = self.db.query_one(f"{_SELECT} WHERE d.name = ?", (name,))
        return self._record(row) if row is not None else None

    def get(self, name: str) -> DatasetRecord:
        """Dataset by name; :class:`NotFoundError` suggests close names."""
        record = self.find(name)
        if record is None:
            raise NotFoundError("dataset", name, self.names())
        return record

    def exists(self, name: str) -> bool:
        return self.db.query_one("SELECT 1 FROM datasets WHERE name = ?", (name,)) is not None

    def _id(self, name: str) -> int:
        row = self.db.query_one("SELECT id FROM datasets WHERE name = ?", (name,))
        if row is None:
            raise NotFoundError("dataset", name, self.names())
        return int(row["id"])

    def names(self) -> list[str]:
        return [row["name"] for row in self.db.query("SELECT name FROM datasets ORDER BY name COLLATE NOCASE")]

    def list(
        self,
        *,
        owner: str | None = None,
        format: str | None = None,
        tag: str | None = None,
        name_like: str | None = None,
        order_by: str = "name",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[DatasetRecord]:
        """Datasets matching every given filter.

        ``name_like`` accepts ``*`` wildcards (``sales_*``); ``order_by`` is
        ``name``, ``created`` or ``updated`` (most recent first).
        """
        if order_by not in _ORDERINGS:
            raise CatalogError(f"cannot order datasets by {order_by!r}; use one of {', '.join(_ORDERINGS)}")
        clauses, params = self._filters(owner=owner, format=format, tag=tag, name_like=name_like)
        sql = f"{_SELECT}{clauses} ORDER BY {_ORDERINGS[order_by]}"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        return [self._record(row) for row in self.db.query(sql, params)]

    def count(self, **filters: Any) -> int:
        clauses, params = self._filters(**filters)
        return int(self.db.scalar(f"SELECT COUNT(*) FROM datasets d{clauses}", params, default=0))

    @staticmethod
    def _filters(
        *, owner: str | None = None, format: str | None = None, tag: str | None = None, name_like: str | None = None
    ) -> tuple[str, list[Any]]:
        conditions: list[str] = []
        params: list[Any] = []
        if owner is not None:
            conditions.append("d.owner = ?")
            params.append(owner)
        if format is not None:
            conditions.append("lower(d.format) = lower(?)")
            params.append(format)
        if tag is not None:
            conditions.append("EXISTS (SELECT 1 FROM dataset_tags t WHERE t.dataset_id = d.id AND t.tag = ?)")
            params.append(normalize_tag(tag))
        if name_like is not None:
            pattern = name_like.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "%")
            conditions.append("d.name LIKE ? ESCAPE '\\'")
            params.append(pattern)
        return (" WHERE " + " AND ".join(conditions) if conditions else ""), params

    # -- writes ------------------------------------------------------------------------

    def register(
        self,
        name: str,
        *,
        location: str = "",
        format: str = "",
        schema: Schema | Mapping[str, Any] | Sequence[Any] | None = None,
        tags: Iterable[str] = (),
        owner: str = "",
        description: str = "",
        properties: Mapping[str, Any] | None = None,
        exist_ok: bool = False,
    ) -> DatasetRecord:
        """Create a dataset.

        With ``exist_ok`` an existing dataset is updated with every non-empty
        argument instead of raising :class:`DuplicateError`; tags are added.
        """
        _check_name(name)
        resolved_schema = _coerce_schema(schema)
        tag_list = sorted({normalize_tag(t) for t in tags})
        if self.exists(name):
            if not exist_ok:
                raise DuplicateError(f"dataset {name!r} is already registered", details={"dataset": name})
            changes: dict[str, Any] = {
                key: value
                for key, value in (
                    ("location", location),
                    ("format", format),
                    ("owner", owner),
                    ("description", description),
                )
                if value
            }
            if resolved_schema is not None:
                changes["schema"] = resolved_schema
            if properties:
                changes["properties"] = dict(properties)
            with self.db.transaction():
                self.update(name, merge_properties=True, **changes)
                if tag_list:
                    self.add_tags(name, *tag_list)
            return self.get(name)
        now = to_timestamp(self.clock())
        with self.db.transaction():
            cursor = self.db.execute(
                "INSERT INTO datasets (name, location, format, schema_json, owner, description, properties_json,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    location,
                    format,
                    dumps(resolved_schema.to_dict()) if resolved_schema is not None else None,
                    owner,
                    description,
                    dumps(dict(properties or {})),
                    now,
                    now,
                ),
            )
            self.db.executemany(
                "INSERT INTO dataset_tags (dataset_id, tag) VALUES (?, ?)",
                [(cursor.lastrowid, tag) for tag in tag_list],
            )
        return self.get(name)

    def update(
        self,
        name: str,
        *,
        location: str = _UNSET,
        format: str = _UNSET,
        schema: Schema | Mapping[str, Any] | Sequence[Any] | None = _UNSET,
        owner: str = _UNSET,
        description: str = _UNSET,
        properties: Mapping[str, Any] = _UNSET,
        tags: Iterable[str] = _UNSET,
        merge_properties: bool = False,
    ) -> DatasetRecord:
        """Change selected fields; ``tags`` replaces the whole tag set."""
        current = self.get(name)
        assignments: list[str] = []
        params: list[Any] = []
        for column, value in (("location", location), ("format", format), ("owner", owner), ("description", description)):
            if value is not _UNSET:
                assignments.append(f"{column} = ?")
                params.append(str(value))
        if schema is not _UNSET:
            resolved = _coerce_schema(schema)
            assignments.append("schema_json = ?")
            params.append(dumps(resolved.to_dict()) if resolved is not None else None)
        if properties is not _UNSET:
            merged = {**current.properties, **properties} if merge_properties else dict(properties)
            assignments.append("properties_json = ?")
            params.append(dumps(merged))
        with self.db.transaction():
            if assignments:
                assignments.append("updated_at = ?")
                params.extend([to_timestamp(self.clock()), current.id])
                self.db.execute(f"UPDATE datasets SET {', '.join(assignments)} WHERE id = ?", params)
            if tags is not _UNSET:
                self.db.execute("DELETE FROM dataset_tags WHERE dataset_id = ?", (current.id,))
                self.db.executemany(
                    "INSERT INTO dataset_tags (dataset_id, tag) VALUES (?, ?)",
                    [(current.id, t) for t in sorted({normalize_tag(t) for t in tags})],
                )
        return self.get(name)

    def rename(self, name: str, new_name: str) -> DatasetRecord:
        _check_name(new_name)
        if self.exists(new_name):
            raise DuplicateError(f"cannot rename {name!r}: dataset {new_name!r} already exists")
        dataset_id = self._id(name)
        with self.db.transaction():
            self.db.execute(
                "UPDATE datasets SET name = ?, updated_at = ? WHERE id = ?",
                (new_name, to_timestamp(self.clock()), dataset_id),
            )
            self.db.execute("UPDATE lineage SET dataset = ? WHERE dataset = ?", (new_name, name))
        return self.get(new_name)

    def delete(self, name: str) -> None:
        """Remove a dataset with its tags and versions (lineage is kept)."""
        dataset_id = self._id(name)
        self.db.execute("DELETE FROM datasets WHERE id = ?", (dataset_id,))

    # -- tags -----------------------------------------------------------------------------

    def add_tags(self, name: str, *tags: str) -> tuple[str, ...]:
        dataset_id = self._id(name)
        with self.db.transaction():
            self.db.executemany(
                "INSERT OR IGNORE INTO dataset_tags (dataset_id, tag) VALUES (?, ?)",
                [(dataset_id, normalize_tag(t)) for t in tags],
            )
            self.db.execute("UPDATE datasets SET updated_at = ? WHERE id = ?", (to_timestamp(self.clock()), dataset_id))
        return self.tags_of(name)

    def remove_tags(self, name: str, *tags: str) -> tuple[str, ...]:
        dataset_id = self._id(name)
        self.db.executemany(
            "DELETE FROM dataset_tags WHERE dataset_id = ? AND tag = ?",
            [(dataset_id, normalize_tag(t)) for t in tags],
        )
        return self.tags_of(name)

    def tags_of(self, name: str) -> tuple[str, ...]:
        dataset_id = self._id(name)
        rows = self.db.query("SELECT tag FROM dataset_tags WHERE dataset_id = ? ORDER BY tag", (dataset_id,))
        return tuple(row["tag"] for row in rows)

    def tag_counts(self) -> dict[str, int]:
        rows = self.db.query("SELECT tag, COUNT(*) AS n FROM dataset_tags GROUP BY tag ORDER BY n DESC, tag")
        return {row["tag"]: row["n"] for row in rows}

    # -- versions ------------------------------------------------------------------------

    def add_version(
        self,
        name: str,
        *,
        row_count: int | None = None,
        content_hash: str | None = None,
        column_stats: Mapping[str, Any] | None = None,
        schema: Schema | Mapping[str, Any] | Sequence[Any] | None = None,
        run_id: str | None = None,
        created_at: _dt.datetime | str | None = None,
    ) -> DatasetVersion:
        """Append a snapshot; version numbers start at 1 per dataset."""
        if row_count is not None and row_count < 0:
            raise CatalogError(f"row_count must not be negative, got {row_count}")
        resolved = _coerce_schema(schema)
        with self.db.transaction():
            dataset_id = self._id(name)
            version = int(
                self.db.scalar("SELECT MAX(version) FROM dataset_versions WHERE dataset_id = ?", (dataset_id,), 0)
            ) + 1
            self.db.execute(
                "INSERT INTO dataset_versions (dataset_id, version, row_count, content_hash, column_stats_json,"
                " schema_json, run_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dataset_id,
                    version,
                    row_count,
                    content_hash,
                    dumps(dict(column_stats or {})),
                    dumps(resolved.to_dict()) if resolved is not None else None,
                    run_id,
                    to_timestamp(created_at) if created_at is not None else to_timestamp(self.clock()),
                ),
            )
        return self.get_version(name, version)

    def snapshot(self, name: str, table: Table, *, run_id: str | None = None) -> DatasetVersion:
        """Record a version computed from a table's content."""
        return self.add_version(
            name,
            row_count=table.num_rows,
            content_hash=table_fingerprint(table),
            column_stats=column_stats(table),
            schema=table.schema,
            run_id=run_id,
        )

    def versions(self, name: str, *, limit: int | None = None) -> list[DatasetVersion]:
        """Versions newest first."""
        dataset_id = self._id(name)
        sql = f"{_VERSION_SELECT} WHERE v.dataset_id = ? ORDER BY v.version DESC"
        params: list[Any] = [dataset_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [DatasetVersion.from_row(row) for row in self.db.query(sql, params)]

    def latest_version(self, name: str) -> DatasetVersion | None:
        found = self.versions(name, limit=1)
        return found[0] if found else None

    def get_version(self, name: str, version: int) -> DatasetVersion:
        row = self.db.query_one(f"{_VERSION_SELECT} WHERE d.name = ? AND v.version = ?", (name, version))
        if row is None:
            available = [str(v.version) for v in self.versions(name)]
            raise NotFoundError(f"version of dataset {name!r}", str(version), available)
        return DatasetVersion.from_row(row)

    def compare_versions(self, name: str, old: int, new: int) -> dict[str, Any]:
        """Differences between two versions: rows, hash, schema and column stats."""
        before, after = self.get_version(name, old), self.get_version(name, new)
        schema_diff = (
            before.schema.diff(after.schema) if before.schema is not None and after.schema is not None else None
        )
        changed_stats = {
            column: {"before": before.column_stats.get(column), "after": stats}
            for column, stats in after.column_stats.items()
            if before.column_stats.get(column) != stats
        }
        row_delta = (
            after.row_count - before.row_count if after.row_count is not None and before.row_count is not None else None
        )
        return {
            "dataset": name,
            "from": old,
            "to": new,
            "row_delta": row_delta,
            "content_changed": before.content_hash != after.content_hash,
            "schema": schema_diff,
            "column_stats": changed_stats,
        }
