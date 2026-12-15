"""Live progress of a pipeline run, driven by its lifecycle events.

:class:`RunProgress` subscribes to the run context's event bus.  On an
interactive terminal it keeps one progress bar on standard error that
advances as steps finish, printing failures and retries above it; when
standard error is redirected it prints one line per finished step instead,
which reads well in CI logs.
"""

from __future__ import annotations

import threading
from typing import IO, Any

from ..core.events import Event, EventBus, Subscription
from ..util.progress import ProgressBar
from ..util.terminal import style, supports_color
from .output import Output


def _isatty(stream: IO[str]) -> bool:
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except ValueError:
        return False


def _rows(payload: dict[str, Any]) -> str:
    rows = payload.get("rows_out")
    return "" if rows is None else f", {rows} row{'s' if rows != 1 else ''}"


class RunProgress:
    """Shows the progress of one run on a text stream.

    ``verbose`` also reports step starts and skipped steps.  The display is
    thread-safe: the threaded executor publishes events from worker threads.
    """

    def __init__(
        self,
        bus: EventBus,
        stream: IO[str],
        *,
        interactive: bool | None = None,
        color: bool | None = None,
        verbose: bool = False,
    ) -> None:
        self.stream = stream
        self.interactive = _isatty(stream) if interactive is None else interactive
        self.color = supports_color(stream) if color is None else color
        self.verbose = verbose
        self.finished = 0
        self.total = 0
        self.failures: list[str] = []
        self._running: list[str] = []
        self._bar: ProgressBar | None = None
        self._lock = threading.RLock()
        self._subs: list[Subscription] = [bus.subscribe("run.*", self.handle), bus.subscribe("step.*", self.handle)]
