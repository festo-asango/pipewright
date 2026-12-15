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

    @classmethod
    def for_output(cls, bus: EventBus, output: Output, *, verbose: bool = False) -> "RunProgress":
        return cls(bus, output.stderr, color=output.error_color, verbose=verbose)

    # Rendering

    def _paint(self, text: str, fg: str, **attributes: bool) -> str:
        return style(text, fg, enabled=self.color, **attributes)

    def _line(self, text: str) -> None:
        """Print a line, keeping a live bar (if any) below it."""
        if self._bar is not None and self.interactive:
            self.stream.write("\r\x1b[K" + text + "\n")
            self.stream.write("\r" + self._bar.render())
        else:
            self.stream.write(text + "\n")
        self.stream.flush()

    def _label(self) -> str:
        if not self._running:
            return ""
        shown = ", ".join(self._running[:3])
        return shown + (f" +{len(self._running) - 3}" if len(self._running) > 3 else "")

    def _advance(self) -> None:
        self.finished += 1
        if self._bar is not None:
            self._bar.label = self._label()
            self._bar.set(self.finished)

    # Events

    def handle(self, event: Event) -> None:
        """Update the display for one run or step event."""
        with self._lock:
            handler = getattr(self, "_on_" + event.kind.replace(".", "_"), None)
            if handler is not None:
                handler(event.payload)

    def _on_run_started(self, p: dict[str, Any]) -> None:
        self.total = len(p.get("steps") or [])
        steps = f"{self.total} step{'s' if self.total != 1 else ''}"
        self._line(f"{self._paint('run', 'cyan', bold=True)} {p.get('run_id')}: {p.get('pipeline')} ({steps}, {p.get('executor')})")
        if self.interactive and self.total:
            self._bar = ProgressBar(self.total, unit="steps", stream=self.stream, interactive=True, color=self.color)

    def _on_step_started(self, p: dict[str, Any]) -> None:
        self._running.append(str(p.get("step")))
        if self._bar is not None:
            self._bar.label = self._label()
            self._bar.set(self.finished)
        elif self.verbose:
            self._line(f"  {self._paint('>', 'cyan')} {p.get('step')} ({p.get('kind')}: {p.get('component')})")

    def _done(self, step: Any) -> None:
        if step in self._running:
            self._running.remove(step)

    def _on_step_finished(self, p: dict[str, Any]) -> None:
        self._done(p.get("step"))
        flag = " [cached]" if p.get("cached") else (" [restored]" if p.get("restored") else "")
        if not self.interactive or self.verbose:
            self._line(f"  {self._paint('ok', 'green', bold=True)} {p.get('step')} in {p.get('duration', 0):.3f}s{_rows(p)}{flag}")
        for warning in p.get("warnings") or ():
            self._line(f"  {self._paint('warning', 'yellow')} {p.get('step')}: {warning}")
        self._advance()

    def _on_step_failed(self, p: dict[str, Any]) -> None:
        self._done(p.get("step"))
        self.failures.append(str(p.get("step")))
        attempts = p.get("attempts") or 1
        tries = f" after {attempts} attempts" if attempts > 1 else ""
        self._line(f"  {self._paint('FAILED', 'red', bold=True)} {p.get('step')}{tries}: {p.get('error')}")
        self._advance()

    def _on_step_skipped(self, p: dict[str, Any]) -> None:
        if self.verbose:
            self._line(f"  {self._paint('-', 'yellow')} {p.get('step')} {p.get('status', 'skipped')}: {p.get('reason')}")
        if self.total:
            self._advance()

    def _on_step_retry(self, p: dict[str, Any]) -> None:
        delay = p.get("delay") or 0
        self._line(f"  {self._paint('retry', 'yellow')} {p.get('step')} attempt {p.get('attempt')} failed ({p.get('error')}); retrying in {delay:g}s")

    def _on_run_finished(self, p: dict[str, Any]) -> None:
        if self._bar is not None:
            self._bar.label = ""
            self._bar.close()
            self._bar = None
        status = str(p.get("status", ""))
        color = "green" if status == "succeeded" else ("red" if status == "failed" else "yellow")
        counts = ", ".join(f"{n} {s}" for s, n in sorted((p.get("counts") or {}).items()))
        self._line(f"{self._paint(status.upper(), color, bold=True)} in {p.get('duration', 0):.3f}s ({counts})")

    def close(self) -> None:
        """Stop listening and finish a bar left open by an interrupted run."""
        with self._lock:
            for sub in self._subs:
                sub.cancel()
            self._subs.clear()
            if self._bar is not None:
                self._bar.close()
                self._bar = None

    def __enter__(self) -> "RunProgress":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
