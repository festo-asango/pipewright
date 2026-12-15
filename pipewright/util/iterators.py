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


def flatten(iterable: Iterable[Any], *, depth: int | None = None, types: tuple[type, ...] = (list, tuple)) -> Iterator[Any]:
    """Flatten nested ``types`` (lists and tuples by default) up to ``depth`` levels (``None`` = fully).

    Strings and mappings are never flattened unless listed in ``types``.
    """
    if depth is not None and depth < 0:
        raise ConfigError("flatten depth must be non-negative", details={"depth": depth})
    for item in iterable:
        if isinstance(item, types) and (depth is None or depth > 0):
            yield from flatten(item, depth=None if depth is None else depth - 1, types=types)
        else:
            yield item


def unique_everseen(iterable: Iterable[T], key: Callable[[T], Any] | None = None) -> Iterator[T]:
    """Yield items not seen before, preserving order; unhashable keys fall back to a slower list scan."""
    seen_hashable: set[Hashable] = set()
    seen_other: list[Any] = []
    for item in iterable:
        marker = key(item) if key is not None else item
        try:
            if marker in seen_hashable:
                continue
            seen_hashable.add(marker)
        except TypeError:
            if marker in seen_other:
                continue
            seen_other.append(marker)
        yield item


def partition(predicate: Callable[[T], Any], iterable: Iterable[T]) -> tuple[list[T], list[T]]:
    """Split into ``(matching, non_matching)`` lists in one pass."""
    matching: list[T] = []
    other: list[T] = []
    for item in iterable:
        (matching if predicate(item) else other).append(item)
    return matching, other


def interleave(*iterables: Iterable[T], longest: bool = False) -> Iterator[T]:
    """Round-robin items; stops at the shortest input, or skips exhausted ones with ``longest``."""
    if not longest:
        for group in zip(*iterables):
            yield from group
        return
    active = collections.deque(iter(it) for it in iterables)
    while active:
        iterator = active.popleft()
        try:
            yield next(iterator)
        except StopIteration:
            continue
        active.append(iterator)


def take(n: int, iterable: Iterable[T]) -> list[T]:
    """The first ``n`` items as a list."""
    if n < 0:
        raise ConfigError("take count must be non-negative", details={"n": n})
    return list(itertools.islice(iterable, n))


def drop(n: int, iterable: Iterable[T]) -> Iterator[T]:
    """Skip the first ``n`` items."""
    if n < 0:
        raise ConfigError("drop count must be non-negative", details={"n": n})
    return itertools.islice(iterable, n, None)


class Peekable(Generic[T]):
    """Iterator wrapper that can look ahead without consuming and push items back.

    >>> p = Peekable([1, 2, 3])
    >>> p.peek(), next(p), p.peek_many(2)
    (1, 1, [2, 3])
    """

    def __init__(self, iterable: Iterable[T]) -> None:
        self._iterator = iter(iterable)
        self._buffer: collections.deque[T] = collections.deque()

    def __iter__(self) -> "Peekable[T]":
        return self

    def __next__(self) -> T:
        if self._buffer:
            return self._buffer.popleft()
        return next(self._iterator)

    def __bool__(self) -> bool:
        return self.peek(_EXHAUSTED) is not _EXHAUSTED

    def peek(self, default: Any = _MISSING) -> T | Any:
        """Next item without consuming it; :class:`StopIteration` at the end unless ``default``."""
        if not self._buffer:
            try:
                self._buffer.append(next(self._iterator))
            except StopIteration:
                if default is _MISSING:
                    raise
                return default
        return self._buffer[0]

    def peek_many(self, n: int) -> list[T]:
        """Up to ``n`` upcoming items without consuming them."""
        while len(self._buffer) < n:
            try:
                self._buffer.append(next(self._iterator))
            except StopIteration:
                break
        return list(itertools.islice(self._buffer, n))

    def prepend(self, *items: T) -> None:
        """Push ``items`` back so they are returned next, in the given order."""
        self._buffer.extendleft(reversed(items))

    def next_if(self, predicate: Callable[[T], bool], default: Any = None) -> T | Any:
        """Consume and return the next item only if it satisfies ``predicate``; otherwise ``default``."""
        item = self.peek(_EXHAUSTED)
        if item is not _EXHAUSTED and predicate(item):
            return next(self)
        return default
