"""SQLite metadata catalog: datasets, versions, runs, lineage.

Typical use::

    from pipewright.catalog import Catalog, CatalogRecorder

    catalog = Catalog("~/.pipewright/catalog.sqlite3")
    catalog.datasets.register("sales", location="data/sales.csv", format="csv", tags=["finance"])
    CatalogRecorder(catalog, ctx.events)   # record runs published on a run's event bus

Submodules are imported on first use (PEP 562), so ``import pipewright.catalog``
does not open SQLite or load optional features until they are needed.
"""

from __future__ import annotations

import importlib
from typing import Any

#: Public name -> submodule that defines it.
_EXPORTS: dict[str, str] = {
    "Catalog": "catalog",
    "CatalogDatabase": "database",
    "column_stats": "datasets",
    "DatasetStore": "datasets",
    "normalize_tag": "datasets",
    "table_fingerprint": "datasets",
    "ImpactReport": "lineage",
    "LineageGraph": "lineage",
    "LineageStore": "lineage",
    "Migration": "migrations",
    "MIGRATIONS": "migrations",
    "DatasetRecord": "models",
    "DatasetVersion": "models",
    "LineageEdge": "models",
    "RunRecord": "models",
    "RunStatus": "models",
    "StepRunRecord": "models",
    "CatalogRecorder": "recorder",
    "RunStore": "runs",
    "search_datasets": "search",
    "SearchHit": "search",
    "SearchQuery": "search",
    "export_catalog": "transfer",
    "import_catalog": "transfer",
    "ImportSummary": "transfer",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    """Import the submodule defining ``name`` on first access (PEP 562)."""
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
