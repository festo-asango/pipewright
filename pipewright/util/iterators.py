"""Iterator helpers that complement :mod:`itertools`.

All functions accept any iterable and, unless noted, consume it lazily so
they work on unbounded streams such as table batches or file lines.
"""

from __future__ import annotations

import collections
import itertools
from typing import Any, Callable, Generic, Hashable, Iterable, Iterator, TypeVar

from ..core.errors import ConfigError

__all__ = [
    "Peekable", "chunked", "drop", "flatten", "interleave", "pairwise", "partition", "take", "unique_everseen", "windowed",
]

T = TypeVar("T")
_MISSING: Any = object()
_EXHAUSTED: Any = object()


def chunked(iterable: Iterable[T], size: int, *, strict: bool = False) -> Iterator[list[T]]:
    """Split into lists of ``size`` items; the last one may be shorter unless ``strict``."""
    if size < 1:
        raise ConfigError("chunk size must be at least 1", details={"size": size})
    iterator = iter(iterable)
    while chunk := list(itertools.islice(iterator, size)):
        if strict and len(chunk) != size:
            raise ValueError(f"iterable length is not a multiple of {size} (last chunk has {len(chunk)})")
        yield chunk


def windowed(iterable: Iterable[T], n: int, *, step: int = 1, fill: Any = _MISSING) -> Iterator[tuple[T, ...]]:
    """Sliding windows of width ``n`` advancing by ``step``.

    Without ``fill`` only complete windows are produced.  With ``fill`` an
    input shorter than ``n`` yields one padded window, and items left over
    after the last complete window yield a final padded window.

    >>> list(windowed([1, 2, 3, 4, 5, 6], 3, step=2, fill=None))
    [(1, 2, 3), (3, 4, 5), (5, 6, None)]
    """
    if n < 1 or step < 1:
        raise ConfigError("window size and step must be at least 1", details={"n": n, "step": step})
    window: collections.deque[Any] = collections.deque(maxlen=n)
    countdown = n
    for item in iterable:
        window.append(item)
        countdown -= 1
        if not countdown:
            countdown = step
            yield tuple(window)
    if fill is _MISSING or not window:
        return
    if len(window) < n:
        yield tuple(window) + (fill,) * (n - len(window))
    elif 0 < countdown < min(step, n):
        window.extend([fill] * countdown)
        yield tuple(window)


def pairwise(iterable: Iterable[T]) -> Iterator[tuple[T, T]]:
    """Overlapping pairs: ``s0, s1, s2`` -> ``(s0, s1), (s1, s2)``."""
    return itertools.pairwise(iterable)
