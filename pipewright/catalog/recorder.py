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

    def attach(self, bus: EventBus) -> "CatalogRecorder":
        """Subscribe to every recorded event kind on ``bus``."""
        for kind in RECORDED_EVENTS:
            self._subscriptions.append(bus.subscribe(kind, self.handle))
        return self

    def detach(self) -> None:
        for subscription in self._subscriptions:
            subscription.cancel()
        self._subscriptions.clear()

    def __enter__(self) -> "CatalogRecorder":
        return self

    def __exit__(self, *exc: object) -> None:
        self.detach()

    def handle(self, event: Event) -> None:
        """Record one event; failures are logged, never raised."""
        handler = {
            "run.started": self._run_started,
            "run.finished": self._run_finished,
            "run.failed": self._run_finished,
            "step.started": self._step_started,
            "step.finished": self._step_finished,
            "step.failed": self._step_finished,
        }.get(event.kind)
        if handler is None:
            return
        try:
            handler(event)
        except (PipewrightError, KeyError, TypeError, ValueError) as exc:
            message = exc.message if isinstance(exc, PipewrightError) else f"missing or invalid field: {exc!r}"
            self.errors.append((event.kind, message))
            log.warning("could not record %s event: %s", event.kind, message)
            return
        self.counts[event.kind] += 1

    # -- runs --------------------------------------------------------------------------

    def _ensure_run(self, event: Event) -> str:
        run_id = str(event.payload["run_id"])
        if self.catalog.runs.find_run(run_id) is None:
            self.catalog.runs.start_run(
                str(event.get("pipeline") or self.default_pipeline),
                run_id=run_id,
                params=event.get("params") or {},
                started_at=event.get("started_at") or _when(event),
            )
        return run_id

    def _run_started(self, event: Event) -> None:
        self._ensure_run(event)

    def _run_finished(self, event: Event) -> None:
        run_id = self._ensure_run(event)
        default = RunStatus.FAILED if event.kind == "run.failed" else RunStatus.SUCCESS
        status = RunStatus.parse(event.get("status") or default)
        if not status.is_terminal:
            status = default
        run = self.catalog.runs.get_run(run_id)
        if run.status.is_terminal:
            return
        error = event.get("error")
        self.catalog.runs.finish_run(
            run_id,
            status,
            error=str(error) if error is not None else None,
            metrics=event.get("metrics") or {},
            finished_at=_when(event),
        )

    # -- steps ---------------------------------------------------------------------------

    def _step_started(self, event: Event) -> None:
        run_id = self._ensure_run(event)
        self.catalog.runs.start_step(run_id, str(event.payload["step"]), started_at=_when(event))

    def _step_finished(self, event: Event) -> None:
        run_id = self._ensure_run(event)
        step = str(event.payload["step"])
        default = RunStatus.FAILED if event.kind == "step.failed" else RunStatus.SUCCESS
        status = RunStatus.parse(event.get("status") or default)
        error = event.get("error")
        self.catalog.runs.finish_step(
            run_id,
            step,
            status if status.is_terminal else default,
            error=str(error) if error is not None else None,
            metrics=event.get("metrics") or {},
            rows_in=event.get("rows_in"),
            rows_out=event.get("rows_out"),
            finished_at=_when(event),
        )
        if self.record_lineage and status is not RunStatus.FAILED:
            self._record_lineage(event, run_id, step)

    def _record_lineage(self, event: Event, run_id: str, step: str) -> None:
        inputs, outputs = _names(event.get("inputs")), _names(event.get("outputs"))
        if not (inputs or outputs):
            return
        if self.register_outputs:
            for name in outputs:
                if not self.catalog.datasets.exists(name):
                    self.catalog.datasets.register(name, description=f"produced by step {step!r}")
        self.catalog.lineage.record(step, inputs=inputs, outputs=outputs, run_id=run_id)
