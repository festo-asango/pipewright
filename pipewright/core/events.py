"""A tiny synchronous publish/subscribe bus.

Pipeline runners publish lifecycle events (``run.started``, ``step.finished``
...) which the catalog, the CLI progress display and the HTTP server consume.
Subscribers may use ``*`` wildcards: ``step.*`` matches ``step.started``.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import logging
import threading
import time
from typing import Any, Callable

log = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Event:
    kind: str
    payload: dict[str, Any]
    timestamp: float = dataclasses.field(default_factory=time.time)

    def get(self, key: str, default: Any = None) -> Any:
        return self.payload.get(key, default)


Handler = Callable[[Event], None]


class Subscription:
    def __init__(self, bus: "EventBus", pattern: str, handler: Handler) -> None:
        self.bus = bus
        self.pattern = pattern
        self.handler = handler

    def cancel(self) -> None:
        self.bus.unsubscribe(self)

    def matches(self, kind: str) -> bool:
        return self.pattern == kind or fnmatch.fnmatchcase(kind, self.pattern)


class EventBus:
    """Synchronous dispatcher; handler exceptions are logged, never raised."""

    def __init__(self, *, keep_history: int = 0) -> None:
        self._subs: list[Subscription] = []
        self._lock = threading.RLock()
        self._history: list[Event] = []
        self._keep = keep_history

    def subscribe(self, pattern: str, handler: Handler) -> Subscription:
        sub = Subscription(self, pattern, handler)
        with self._lock:
            self._subs.append(sub)
        return sub

    def on(self, pattern: str) -> Callable[[Handler], Handler]:
        def decorator(handler: Handler) -> Handler:
            self.subscribe(pattern, handler)
            return handler

        return decorator

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    def publish(self, kind: str, payload: dict[str, Any] | None = None) -> Event:
        event = Event(kind, dict(payload or {}))
        with self._lock:
            targets = [s for s in self._subs if s.matches(kind)]
            if self._keep:
                self._history.append(event)
                del self._history[: -self._keep]
        for sub in targets:
            try:
                sub.handler(event)
            except Exception:  # noqa: BLE001 - subscribers must not break runs
                log.exception("event handler for %r failed", kind)
        return event

    @property
    def history(self) -> list[Event]:
        with self._lock:
            return list(self._history)

    def clear(self) -> None:
        with self._lock:
            self._subs.clear()
            self._history.clear()


class EventRecorder:
    """Collects events; handy in tests and for run summaries."""

    def __init__(self, bus: EventBus, pattern: str = "*") -> None:
        self.events: list[Event] = []
        self._sub = bus.subscribe(pattern, self.events.append)

    def kinds(self) -> list[str]:
        return [e.kind for e in self.events]

    def stop(self) -> None:
        self._sub.cancel()
