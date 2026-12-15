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
