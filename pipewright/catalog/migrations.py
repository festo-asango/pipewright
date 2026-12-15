"""Versioned schema migrations for the catalog database.

The applied version is tracked in ``schema_migrations``.  Migrations are
plain SQL statement lists applied in order, each inside its own
transaction, so a failure leaves the database at the last good version.
Opening a database written by a newer release fails loudly instead of
silently misreading it.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import sqlite3
from typing import Sequence

from ..core.errors import CatalogError


@dataclasses.dataclass(frozen=True)
class Migration:
    """One schema step: ``version`` must increase by one each time."""

    version: int
    description: str
    statements: tuple[str, ...]


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        1,
        "datasets and tags",
        (
            """CREATE TABLE datasets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                location TEXT NOT NULL DEFAULT '',
                format TEXT NOT NULL DEFAULT '',
                schema_json TEXT,
                owner TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                properties_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""",
            """CREATE TABLE dataset_tags (
                dataset_id INTEGER NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
                tag TEXT NOT NULL,
                PRIMARY KEY (dataset_id, tag)
            )""",
            "CREATE INDEX idx_dataset_tags_tag ON dataset_tags(tag)",
        ),
    ),
    Migration(
        2,
        "dataset versions",
        (
            """CREATE TABLE dataset_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_id INTEGER NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
                version INTEGER NOT NULL,
                row_count INTEGER,
                content_hash TEXT,
                column_stats_json TEXT,
                schema_json TEXT,
                run_id TEXT,
                created_at TEXT NOT NULL,
                UNIQUE (dataset_id, version)
            )""",
        ),
    ),
    Migration(
        3,
        "pipeline runs and step runs",
        (
            """CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                pipeline TEXT NOT NULL,
                status TEXT NOT NULL,
                params_json TEXT,
                metrics_json TEXT,
                error TEXT,
                started_at TEXT,
                finished_at TEXT
            )""",
            """CREATE TABLE step_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                step TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                error TEXT,
                metrics_json TEXT,
                rows_in INTEGER,
                rows_out INTEGER,
                attempts INTEGER NOT NULL DEFAULT 1,
                UNIQUE (run_id, step)
            )""",
        ),
    ),
    Migration(
        4,
        "lineage",
        (
            """CREATE TABLE lineage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT REFERENCES runs(run_id) ON DELETE CASCADE,
                pipeline TEXT NOT NULL DEFAULT '',
                step TEXT NOT NULL,
                dataset TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('input', 'output')),
                created_at TEXT NOT NULL
            )""",
            "CREATE UNIQUE INDEX idx_lineage_unique ON lineage(IFNULL(run_id, ''), pipeline, step, dataset, role)",
        ),
    ),
    Migration(
        5,
        "query indexes",
        (
            "CREATE INDEX idx_runs_pipeline_started ON runs(pipeline, started_at)",
            "CREATE INDEX idx_runs_status ON runs(status)",
            "CREATE INDEX idx_lineage_dataset ON lineage(dataset, role)",
            "CREATE INDEX idx_versions_dataset ON dataset_versions(dataset_id, version)",
        ),
    ),
)

_VERSION_TABLE = """CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at TEXT NOT NULL
)"""


def validate_migrations(migrations: Sequence[Migration]) -> None:
    """Check that versions start at 1 and increase by exactly one."""
    for expected, migration in enumerate(migrations, start=1):
        if migration.version != expected:
            raise CatalogError(
                f"migration versions must be contiguous from 1; found {migration.version} at position {expected}",
                details={"version": migration.version},
            )
        if not migration.statements:
            raise CatalogError(f"migration {migration.version} has no statements")


def current_version(conn: sqlite3.Connection) -> int:
    """Schema version recorded in the database (0 for a fresh one)."""
    conn.execute(_VERSION_TABLE)
    row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    return int(row[0] or 0)


def applied_migrations(conn: sqlite3.Connection) -> list[dict[str, object]]:
    conn.execute(_VERSION_TABLE)
    rows = conn.execute("SELECT version, description, applied_at FROM schema_migrations ORDER BY version").fetchall()
    return [{"version": r[0], "description": r[1], "applied_at": r[2]} for r in rows]


def pending_migrations(conn: sqlite3.Connection, migrations: Sequence[Migration] = MIGRATIONS) -> list[Migration]:
    version = current_version(conn)
    return [m for m in migrations if m.version > version]


def migrate(
    conn: sqlite3.Connection,
    *,
    target: int | None = None,
    migrations: Sequence[Migration] = MIGRATIONS,
) -> list[int]:
    """Apply pending migrations up to ``target`` (default: latest).

    Returns the versions applied.  The connection must be in autocommit mode
    (``isolation_level=None``) because each migration manages its own
    transaction.
    """
    validate_migrations(migrations)
    latest = migrations[-1].version if migrations else 0
    target = latest if target is None else target
    if not 0 <= target <= latest:
        raise CatalogError(f"cannot migrate to version {target}; known versions are 0-{latest}")
    version = current_version(conn)
    if version > latest:
        raise CatalogError(
            f"catalog schema version {version} is newer than this release supports ({latest}); upgrade pipewright",
            details={"version": version, "supported": latest},
        )
    if target < version:
        raise CatalogError(f"catalog is already at version {version}; downgrading to {target} is not supported")
    applied: list[int] = []
    for migration in migrations:
        if not version < migration.version <= target:
            continue
        try:
            conn.execute("BEGIN IMMEDIATE")
            for statement in migration.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (migration.version, migration.description, _dt.datetime.now(_dt.timezone.utc).isoformat()),
            )
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise CatalogError(
                f"migration {migration.version} ({migration.description}) failed: {exc}",
                details={"version": migration.version},
            ) from exc
        applied.append(migration.version)
    return applied
