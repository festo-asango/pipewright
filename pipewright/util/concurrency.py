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


def imap_ordered(fn: Callable[[T], R], items: Iterable[T], *, max_workers: int = 4, max_pending: int | None = None,
                 timeout: float | None = None, item_timeout: float | None = None, executor: cf.Executor | None = None) -> Iterator[R]:
    """Lazily yield ``fn(item)`` for every item, in input order.

    ``timeout`` bounds the whole operation and ``item_timeout`` how long to
    wait for any single result once it is next in line; exceeding either
    raises :class:`TimeoutError`.  On the first failure every queued task is
    cancelled and the exception propagates (running tasks finish in the
    background, as threads cannot be interrupted).  Passing an ``executor``
    reuses an existing pool, which is then left open.
    """
    limit = _validate(max_workers, max_pending)
    deadline = None if timeout is None else time.monotonic() + timeout
    own_pool = executor is None
    pool = executor or cf.ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="pipewright-map")
    queue: collections.deque[tuple[int, cf.Future[R]]] = collections.deque()
    source = iter(enumerate(items))
    exhausted = False
    try:
        while True:
            while not exhausted and len(queue) < limit:
                try:
                    index, item = next(source)
                except StopIteration:
                    exhausted = True
                    break
                queue.append((index, pool.submit(fn, item)))
            if not queue:
                return
            index, future = queue.popleft()
            try:
                result = future.result(timeout=_remaining(deadline, item_timeout))
            except cf.TimeoutError:
                limit_text = f"timeout {timeout:g}s" if timeout is not None else f"item timeout {item_timeout:g}s"
                raise TimeoutError(f"parallel map timed out waiting for item {index} ({limit_text})") from None
            except BaseException as exc:
                raise _annotate(exc, index)
            yield result
    finally:
        for _, future in queue:
            future.cancel()
        if own_pool:
            pool.shutdown(wait=False, cancel_futures=True)


def parallel_map(fn: Callable[[T], R], items: Iterable[T], *, max_workers: int = 4, max_pending: int | None = None,
                 timeout: float | None = None, item_timeout: float | None = None, return_exceptions: bool = False) -> list[R | BaseException]:
    """Apply ``fn`` to every item using threads and return the results in input order.

    With ``return_exceptions`` failures are returned in place of results
    instead of aborting the whole map (timeouts still raise).
    """
    if return_exceptions:

        def safe(item: T) -> Any:
            try:
                return fn(item)
            except Exception as exc:  # noqa: BLE001 - returned to the caller by request
                return exc

        target: Callable[[T], Any] = safe
    else:
        target = fn
    options = {"max_workers": max_workers, "max_pending": max_pending, "timeout": timeout, "item_timeout": item_timeout}
    return list(imap_ordered(target, items, **options))  # type: ignore[arg-type]
