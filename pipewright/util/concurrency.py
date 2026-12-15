"""Bounded, ordered parallel map over a thread pool.

Results come back in input order as soon as the next one is ready, at most
``max_pending`` tasks are in flight (so huge iterables are consumed lazily),
timeouts apply overall and per item, and the first failure cancels queued
work.  Threads suit I/O-bound work; the GIL limits CPU-bound speed-ups.
"""

from __future__ import annotations

import collections
import concurrent.futures as cf
import time
from typing import Any, Callable, Iterable, Iterator, TypeVar

from ..core.errors import ConfigError

__all__ = ["imap_ordered", "parallel_map"]

T = TypeVar("T")
R = TypeVar("R")


def _validate(max_workers: int, max_pending: int | None) -> int:
    if max_workers < 1:
        raise ConfigError("max_workers must be at least 1", details={"max_workers": max_workers})
    pending = max_pending if max_pending is not None else max_workers * 2
    if pending < max_workers:
        raise ConfigError("max_pending must be at least max_workers", details={"max_pending": max_pending, "max_workers": max_workers})
    return pending


def _remaining(deadline: float | None, per_item: float | None) -> float | None:
    if deadline is None:
        return per_item
    left = max(0.0, deadline - time.monotonic())
    return left if per_item is None else min(left, per_item)


def _annotate(exc: BaseException, index: int) -> BaseException:
    exc.add_note(f"raised while processing item {index} in a parallel map")
    return exc
