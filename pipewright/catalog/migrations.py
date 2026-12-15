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
