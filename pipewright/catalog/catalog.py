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
