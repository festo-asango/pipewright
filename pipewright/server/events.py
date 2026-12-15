"""Fan-out of run events to server-sent-event (SSE) clients.

Background runs publish their pipeline events into an :class:`EventHub`;
every ``GET /api/events`` connection holds a :class:`Subscription` and
receives the events as ``text/event-stream`` frames.  The hub keeps the
latest events so a reconnecting browser can send ``Last-Event-ID`` and
receive what it missed.
"""

from __future__ import annotations

import fnmatch
import itertools
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterator

from ..cli.output import dumps_json


@dataclass(frozen=True)
class HubEvent:
    """One published event with its stream position ``id``."""

    id: int
    kind: str
    data: dict[str, Any]
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "timestamp": self.timestamp, **self.data}


def format_sse(event: HubEvent) -> bytes:
    """``event`` as one SSE frame (``id``, ``event`` and a JSON ``data`` line)."""
    payload = dumps_json(event.to_dict(), indent=None)
    return f"id: {event.id}\nevent: {event.kind}\ndata: {payload}\n\n".encode("utf-8")


class Subscription:
    """A client's queue of events; iterate :meth:`frames` to stream them."""

    def __init__(self, hub: "EventHub", pattern: str, max_queue: int) -> None:
        self.hub = hub
        self.pattern = pattern
        self.queue: queue.Queue[HubEvent | None] = queue.Queue(max_queue)
        self.dropped = 0

    def matches(self, kind: str) -> bool:
        return fnmatch.fnmatchcase(kind, self.pattern)

    def offer(self, event: HubEvent) -> None:
        """Queue ``event``; a client that stops reading loses events rather than blocking runs."""
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            self.dropped += 1

    def get(self, timeout: float | None = None) -> HubEvent | None:
        """The next event, or ``None`` after ``timeout`` seconds or once closed."""
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def frames(self, *, heartbeat: float = 15.0, limit: int | None = None) -> Iterator[bytes]:
        """SSE frames, with a comment line every ``heartbeat`` idle seconds.

        Stops after ``limit`` events, when the hub closes, or when the
        consumer stops iterating (the subscription is then cancelled).
        """
        sent = 0
        try:
            yield b": connected\n\n"
            while limit is None or sent < limit:
                event = self.get(timeout=heartbeat)
                if event is None:
                    if self.hub.closed:
                        return
                    yield b": keep-alive\n\n"
                    continue
                yield format_sse(event)
                sent += 1
        finally:
            self.cancel()

    def cancel(self) -> None:
        self.hub.unsubscribe(self)

    def close(self) -> None:
        """Wake the reader so it can notice the hub closed."""
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass
