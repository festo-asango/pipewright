"""The :class:`Catalog` facade tying datasets, runs and lineage together."""

from __future__ import annotations

import datetime as _dt
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from ..core.config import Settings
from ..core.ids import utcnow
from .database import MEMORY, CatalogDatabase
from .datasets import DatasetStore
from .lineage import ImpactReport, LineageStore
from .runs import RunStore
from .search import SearchHit, SearchQuery, search_datasets
from .transfer import ImportSummary, export_catalog, import_catalog, read_import, write_export


class Catalog:
    """Metadata catalog stored in one SQLite database.

    >>> catalog = Catalog()                       # in memory
    >>> catalog.datasets.register("sales", format="csv", tags=["finance"])  # doctest: +SKIP
    >>> run = catalog.runs.start_run("daily_sales")                         # doctest: +SKIP

    Components are exposed as :attr:`datasets`, :attr:`runs` and
    :attr:`lineage`; the facade adds search, impact analysis, retention and
    export/import.
    """

    def __init__(
        self,
        path: str | os.PathLike[str] = MEMORY,
        *,
        auto_migrate: bool = True,
        clock: Callable[[], _dt.datetime] = utcnow,
    ) -> None:
        self.db = CatalogDatabase(path, auto_migrate=auto_migrate)
        self.clock = clock
        self.datasets = DatasetStore(self.db, clock=clock)
        self.runs = RunStore(self.db, clock=clock)
        self.lineage = LineageStore(self.db, clock=clock)

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "Catalog":
        """Open the catalog configured in :class:`~pipewright.core.config.Settings`."""
        settings = settings or Settings.load()
        return cls(settings.catalog_file)

    @property
    def path(self) -> str:
        return self.db.path

    @property
    def schema_version(self) -> int:
        return self.db.schema_version

    # -- queries ---------------------------------------------------------------------

    def search(self, query: str | SearchQuery, *, limit: int | None = 50) -> list[SearchHit]:
        """Search datasets; see :mod:`pipewright.catalog.search` for the syntax."""
        return search_datasets(self.datasets, query, limit=limit)

    def impact(self, dataset: str, *, depth: int | None = None) -> ImpactReport:
        """What is affected downstream if ``dataset`` changes."""
        return self.lineage.graph().impact(dataset, depth=depth)

    def describe_dataset(self, name: str) -> dict[str, Any]:
        """Dataset metadata with its latest version and lineage neighbours."""
        record = self.datasets.get(name)
        latest = self.datasets.latest_version(name)
        graph = self.lineage.graph()
        neighbours: dict[str, Any] = {"upstream": {}, "downstream": {}, "producers": [], "consumers": []}
        if name in graph:
            neighbours = {
                "upstream": graph.upstream(name, depth=1),
                "downstream": graph.downstream(name, depth=1),
                "producers": graph.producers(name),
                "consumers": graph.consumers(name),
            }
        return {
            **record.to_dict(),
            "latest_version": latest.to_dict() if latest is not None else None,
            "lineage": neighbours,
            "recent_runs": self.lineage.runs_of_dataset(name)[:10],
        }
