"""Progress bars and spinners for long-running command-line work.

Interactive terminals are redrawn in place; redirected output (logs, CI) gets
a plain line at every 10% step and only the start and end of a spinner.
"""

from __future__ import annotations

import itertools
import sys
import threading
import time
from typing import IO, Any, Callable, Iterable, Iterator, TypeVar

from ..core.errors import ConfigError
from .numbers import compact_number, format_duration
from .terminal import Style, pad, supports_color, terminal_width, truncate_visible, visible_width

__all__ = ["ProgressBar", "Spinner", "track"]

T = TypeVar("T")

SPINNER_FRAMES = {"dots": "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", "line": "-\\|/", "arc": "◜◠◝◞◡◟"}


def _isatty(stream: IO[str]) -> bool:
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except ValueError:  # closed stream
        return False


class ProgressBar:
    """A progress bar with percentage, counts, rate and estimated time remaining.

    ``total=None`` shows a counter without percentage or ETA.  The rate is an
    exponential moving average weighted by ``smoothing``, which keeps the ETA
    stable when item durations vary::

        loading  42% |████████▍           | 420/1000 [00:12<00:16, 35.1 rows/s]
    """

    def __init__(self, total: int | float | None = None, *, label: str = "", unit: str = "it", width: int | None = None,
                 stream: IO[str] | None = None, interactive: bool | None = None, min_interval: float = 0.1,
                 smoothing: float = 0.3, clock: Callable[[], float] = time.monotonic, color: bool | None = None) -> None:
        if total is not None and total < 0:
            raise ConfigError("progress total must be non-negative", details={"total": total})
        if not 0 < smoothing <= 1:
            raise ConfigError("smoothing must be in (0, 1]", details={"smoothing": smoothing})
        self.total = total
        self.label = label
        self.unit = unit
        self.stream = stream if stream is not None else sys.stderr
        self.interactive = _isatty(self.stream) if interactive is None else interactive
        self.width = width
        self.min_interval = min_interval
        self.smoothing = smoothing
        self._clock = clock
        self._color = supports_color(self.stream) if color is None else color
        self.count: float = 0
        self._start = clock()
        self._last_render = float("-inf")
        self._last_sample = (self._start, 0.0)
        #: Smoothed items per second (``None`` until there is a measurement).
        self.rate: float | None = None
        self._last_decile = -1
        self._closed = False
        self._lock = threading.Lock()

    @property
    def elapsed(self) -> float:
        """Seconds since the bar was created."""
        return self._clock() - self._start

    @property
    def eta(self) -> float | None:
        """Estimated seconds remaining, or ``None`` when unknown."""
        if self.total is None or not self.rate:
            return None
        return max(0.0, (self.total - self.count) / self.rate)

    def update(self, n: int | float = 1) -> None:
        """Advance by ``n`` items and redraw if enough time has passed."""
        self.set(self.count + n)

    def set(self, value: int | float) -> None:
        """Set the absolute progress value."""
        with self._lock:
            if self._closed:
                return
            self.count = value
            now = self._clock()
            sample_time, sample_count = self._last_sample
            if now > sample_time:
                instant = (value - sample_count) / (now - sample_time)
                self.rate = instant if self.rate is None else self.smoothing * instant + (1 - self.smoothing) * self.rate
                self._last_sample = (now, value)
            self._maybe_render(now)

    @staticmethod
    def _count(value: float) -> str:
        return f"{value:g}" if abs(value) < 10_000 else compact_number(value)

    def _maybe_render(self, now: float, *, force: bool = False) -> None:
        if self.interactive:
            if force or now - self._last_render >= self.min_interval:
                self._write("\r" + self.render())
                self._last_render = now
            return
        decile = int(10 * self.count / self.total) if self.total else -1
        if force or (self.total and decile > self._last_decile):
            self._last_decile = decile
            self._write(self.render() + "\n")

    def _write(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()

    def render(self) -> str:
        """The current progress line (without carriage return or newline)."""
        rate = f"{compact_number(self.rate, precision=1)} {self.unit}/s" if self.rate else f"? {self.unit}/s"
        elapsed = format_duration(self.elapsed)
        prefix = f"{self.label}  " if self.label else ""
        if self.total is None:
            return f"{prefix}{self._count(self.count)} {self.unit} [{elapsed}, {rate}]"
        fraction = min(1.0, self.count / self.total) if self.total else 1.0
        counts = f"{self._count(self.count)}/{self._count(self.total)}"
        stats = f" {counts} [{elapsed}<{format_duration(self.eta)}, {rate}]"
        percent = f"{fraction * 100:3.0f}%"
        available = (self.width or min(terminal_width(), 100)) - visible_width(prefix + percent + stats) - 3
        return f"{prefix}{percent} |{self._bar(fraction, max(10, available))}|{stats}"

    def _bar(self, fraction: float, width: int) -> str:
        eighths = "▏▎▍▌▋▊▉"
        filled = fraction * width
        full = int(filled)
        partial = int((filled - full) * 8)
        bar = "█" * full + (eighths[partial - 1] if partial and full < width else "")
        bar = pad(bar, width)
        if self._color:
            done = Style(fg="green" if fraction >= 1 else "cyan")
            return done.apply(bar[: len(bar.rstrip())], enabled=True) + bar[len(bar.rstrip()) :]
        return bar

    def close(self) -> None:
        """Draw the final state and move to a new line."""
        with self._lock:
            if self._closed:
                return
            if self.interactive:
                self._maybe_render(self._clock(), force=True)
                self._write("\n")
            elif not self.total or self._last_decile < 10:
                self._maybe_render(self._clock(), force=True)
            self._closed = True

    def __enter__(self) -> "ProgressBar":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def track(iterable: Iterable[T], total: int | None = None, **options: Any) -> Iterator[T]:
    """Iterate while displaying a :class:`ProgressBar`; ``total`` defaults to ``len(iterable)``."""
    if total is None and hasattr(iterable, "__len__"):
        total = len(iterable)  # type: ignore[arg-type]
    with ProgressBar(total, **options) as bar:
        for item in iterable:
            yield item
            bar.update()


class Spinner:
    """An animated spinner shown while a block of work runs.

    Used as a context manager it ends with a success mark, or a failure
    mark if the block raised::

        with Spinner("building index"):
            build()
    """

    def __init__(self, message: str = "", *, frames: str = "dots", interval: float = 0.08, stream: IO[str] | None = None,
                 interactive: bool | None = None, color: bool | None = None) -> None:
        self.message = message
        self.frames = SPINNER_FRAMES.get(frames, frames)
        if not self.frames:
            raise ConfigError("spinner needs at least one frame")
        self.interval = interval
        self.stream = stream if stream is not None else sys.stderr
        self.interactive = _isatty(self.stream) if interactive is None else interactive
        self._color = supports_color(self.stream) if color is None else color
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._width = 0

    def _draw(self, text: str) -> None:
        with self._lock:
            limit = max(terminal_width() - 1, 10)
            line = truncate_visible(text, limit)
            width = visible_width(line)
            self.stream.write("\r" + line + " " * max(0, self._width - width))
            self.stream.flush()
            self._width = width

    def _spin(self) -> None:
        for frame in itertools.cycle(self.frames):
            if self._stop.is_set():
                return
            self._draw(f"{Style(fg='cyan').apply(frame, enabled=self._color)} {self.message}")
            self._stop.wait(self.interval)

    def start(self) -> "Spinner":
        """Begin animating in a background thread (or print the message when not interactive)."""
        if self._thread is not None:
            return self
        if not self.interactive:
            self.stream.write(f"{self.message}...\n")
            self.stream.flush()
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._spin, name="pipewright-spinner", daemon=True)
        self._thread.start()
        return self

    def stop(self, final: str | None = None, *, symbol: str = "✔", fg: str = "green") -> None:
        """Stop animating and print ``final`` (defaults to the message) with ``symbol``."""
        if self._thread is not None:
            self._stop.set()
            self._thread.join()
            self._thread = None
        text = final if final is not None else self.message
        line = f"{Style(fg=fg).apply(symbol, enabled=self._color)} {text}"
        if self.interactive:
            self._draw(line)
            self.stream.write("\n")
        else:
            self.stream.write(line + "\n")
        self.stream.flush()

    def __enter__(self) -> "Spinner":
        return self.start()

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: Any) -> None:
        if exc is None:
            self.stop()
        else:
            self.stop(f"{self.message} ({type(exc).__name__}: {exc})", symbol="✖", fg="red")
