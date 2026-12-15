"""Per-run execution context shared by sources, transforms and sinks."""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import threading
import time
from pathlib import Path
from typing import Any, Iterator, Mapping

from .errors import Cancelled
from .events import EventBus
from .ids import new_run_id


class Metrics:
    """Thread-safe counters, gauges and timers collected during a run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: dict[str, float] = {}
        self.gauges: dict[str, float] = {}
        self.timers: dict[str, list[float]] = {}

    def incr(self, name: str, amount: float = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + amount

    def gauge(self, name: str, value: float) -> None:
        with self._lock:
            self.gauges[name] = value

    def observe(self, name: str, seconds: float) -> None:
        with self._lock:
            self.timers.setdefault(name, []).append(seconds)

    @contextlib.contextmanager
    def timer(self, name: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.observe(name, time.perf_counter() - start)

    def merge(self, other: "Metrics", prefix: str = "") -> None:
        with self._lock:
            for k, v in other.counters.items():
                self.counters[prefix + k] = self.counters.get(prefix + k, 0) + v
            for k, v in other.gauges.items():
                self.gauges[prefix + k] = v
            for k, v in other.timers.items():
                self.timers.setdefault(prefix + k, []).extend(v)

    def summary(self) -> dict[str, Any]:
        with self._lock:
            timers = {
                name: {
                    "count": len(values),
                    "total": sum(values),
                    "mean": sum(values) / len(values) if values else 0.0,
                    "max": max(values) if values else 0.0,
                }
                for name, values in self.timers.items()
            }
            return {"counters": dict(self.counters), "gauges": dict(self.gauges), "timers": timers}


class CancelToken:
    """Cooperative cancellation flag checked between units of work."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason: str | None = None

    def cancel(self, reason: str = "cancelled") -> None:
        self.reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise Cancelled(self.reason or "cancelled")

    def wait(self, timeout: float) -> bool:
        """Sleep up to ``timeout`` seconds; return True if cancelled meanwhile."""
        return self._event.wait(timeout)


@dataclasses.dataclass
class RunContext:
    """Everything a component may need while a pipeline runs.

    Contexts form a tree: :meth:`child` creates a context for a single step
    that shares the run id, cancellation token, event bus and metrics.
    """

    run_id: str = dataclasses.field(default_factory=new_run_id)
    params: dict[str, Any] = dataclasses.field(default_factory=dict)
    workdir: Path = dataclasses.field(default_factory=Path.cwd)
    logger: logging.Logger = dataclasses.field(default_factory=lambda: logging.getLogger("pipewright.run"))
    metrics: Metrics = dataclasses.field(default_factory=Metrics)
    events: EventBus = dataclasses.field(default_factory=EventBus)
    cancel_token: CancelToken = dataclasses.field(default_factory=CancelToken)
    step: str | None = None
    parent: "RunContext | None" = None
    state: dict[str, Any] = dataclasses.field(default_factory=dict)

    def child(self, step: str, **params: Any) -> "RunContext":
        merged = dict(self.params)
        merged.update(params)
        return dataclasses.replace(
            self,
            params=merged,
            logger=self.logger.getChild(step),
            step=step,
            parent=self,
            state={},
        )

    @property
    def path(self) -> str:
        parts = []
        node: RunContext | None = self
        while node is not None:
            if node.step:
                parts.append(node.step)
            node = node.parent
        return "/".join(reversed(parts))

    def param(self, name: str, default: Any = None) -> Any:
        return self.params.get(name, default)

    def resolve_path(self, path: str | Path) -> Path:
        candidate = Path(path).expanduser()
        return candidate if candidate.is_absolute() else self.workdir / candidate

    def check_cancelled(self) -> None:
        self.cancel_token.raise_if_cancelled()

    def emit(self, kind: str, **payload: Any) -> None:
        data = {"run_id": self.run_id}
        if self.step:
            data["step"] = self.step
        data.update(payload)
        self.events.publish(kind, data)

    def with_params(self, params: Mapping[str, Any]) -> "RunContext":
        merged = dict(self.params)
        merged.update(params)
        return dataclasses.replace(self, params=merged)
