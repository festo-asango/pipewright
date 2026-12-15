"""Record pipeline lifecycle events from an :class:`EventBus` into the catalog.

Pipeline runners publish ``run.started``, ``run.finished``,
``step.started``, ``step.finished`` and ``step.failed`` (see
:meth:`pipewright.core.context.RunContext.emit`).  A
:class:`CatalogRecorder` subscribed to the bus turns them into run, step and
lineage rows.  Recognised payload keys:

* run events: ``run_id`` (required), ``pipeline``, ``params``, ``status``,
  ``error``, ``metrics``
* step events: ``run_id`` and ``step`` (required), ``status``, ``error``,
  ``metrics``, ``rows_in``, ``rows_out``, ``inputs``/``outputs`` (dataset
  names, recorded as lineage)

Problems are logged and kept in :attr:`CatalogRecorder.errors`; they never
propagate into the pipeline run.
"""

from __future__ import annotations

import collections
import datetime as _dt
import logging
from typing import Any, Iterable

from ..core.errors import PipewrightError
from ..core.events import Event, EventBus, Subscription
from .catalog import Catalog
from .models import RunStatus

log = logging.getLogger(__name__)

RECORDED_EVENTS = ("run.started", "run.finished", "run.failed", "step.started", "step.finished", "step.failed")


def _when(event: Event) -> _dt.datetime:
    return _dt.datetime.fromtimestamp(event.timestamp, tz=_dt.timezone.utc)


def _names(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Iterable):
        return [str(v) for v in value if v]
    return [str(value)]


class CatalogRecorder:
    """Bridges an event bus to a catalog.

    ``register_outputs`` registers datasets written by steps that are not in
    the catalog yet, so lineage always points at known datasets.
    """

    def __init__(
        self,
        catalog: Catalog,
        bus: EventBus | None = None,
        *,
        record_lineage: bool = True,
        register_outputs: bool = False,
        default_pipeline: str = "unknown",
    ) -> None:
        self.catalog = catalog
        self.record_lineage = record_lineage
        self.register_outputs = register_outputs
        self.default_pipeline = default_pipeline
        self.errors: list[tuple[str, str]] = []
        self.counts: collections.Counter[str] = collections.Counter()
        self._subscriptions: list[Subscription] = []
        if bus is not None:
            self.attach(bus)
