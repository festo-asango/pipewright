"""In-memory and on-disk caches.

* :class:`LRUCache`: thread-safe least-recently-used cache with optional expiry.
* :func:`memoize`: caches function results, with a pluggable key function.
* :class:`DiskCache`: JSON or pickle files under a directory, keyed by
  :func:`~pipewright.core.ids.stable_hash`, surviving process restarts.
"""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import functools
import json
import math
import os
import pickle
import threading
import time
from pathlib import Path
from typing import Any, Callable, Generic, Hashable, Iterator, TypeVar

from ..core.errors import ConfigError
from ..core.ids import stable_hash
from .fs import atomic_write

__all__ = ["CacheStats", "DiskCache", "LRUCache", "make_key", "memoize"]

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")
F = TypeVar("F", bound=Callable[..., Any])

_MISSING = object()
# What reading a truncated, foreign or corrupt entry file can raise.
_UNREADABLE = (OSError, ValueError, KeyError, TypeError, EOFError, pickle.UnpicklingError)


@dataclasses.dataclass
class CacheStats:
    """Counters describing cache effectiveness."""

    hits: int = 0
    misses: int = 0
    evictions: int = 0
    expirations: int = 0
    size: int = 0
    maxsize: int | None = None

    @property
    def hit_rate(self) -> float:
        """Fraction of lookups that were hits (0 when there were none)."""
        total = self.hits + self.misses
        return self.hits / total if total else 0.0


class LRUCache(Generic[K, V]):
    """Thread-safe least-recently-used cache.

    ``maxsize`` bounds the entry count and ``ttl`` gives entries a default
    lifetime in seconds (``None`` means unbounded / never expires).  Expired
    entries are dropped lazily on access and by :meth:`purge_expired`.
    """

    def __init__(self, maxsize: int | None = 128, ttl: float | None = None, *, clock: Callable[[], float] = time.monotonic) -> None:
        if maxsize is not None and maxsize < 1:
            raise ConfigError("cache maxsize must be at least 1 (or None for unbounded)", details={"maxsize": maxsize})
        if ttl is not None and ttl <= 0:
            raise ConfigError("cache ttl must be positive", details={"ttl": ttl})
        self.maxsize = maxsize
        self.ttl = ttl
        self._clock = clock
        self._data: collections.OrderedDict[K, tuple[V, float | None]] = collections.OrderedDict()
        self._lock = threading.RLock()
        self._stats = CacheStats(maxsize=maxsize)

    def _expired(self, expires: float | None, now: float) -> bool:
        return expires is not None and now >= expires

    def get(self, key: K, default: Any = None) -> V | Any:
        """Return the cached value (marking it recently used) or ``default``."""
        with self._lock:
            entry = self._data.get(key, _MISSING)
            if entry is _MISSING:
                self._stats.misses += 1
                return default
            value, expires = entry  # type: ignore[misc]
            if self._expired(expires, self._clock()):
                del self._data[key]
                self._stats.expirations += 1
                self._stats.misses += 1
                return default
            self._data.move_to_end(key)
            self._stats.hits += 1
            return value

    def set(self, key: K, value: V, ttl: float | None | object = _MISSING) -> None:
        """Store ``value``; ``ttl`` overrides the cache default for this entry (``None`` = no expiry)."""
        lifetime = self.ttl if ttl is _MISSING else ttl
        if lifetime is not None and lifetime <= 0:  # type: ignore[operator]
            raise ConfigError("entry ttl must be positive", details={"ttl": lifetime})
        with self._lock:
            expires = None if lifetime is None else self._clock() + lifetime  # type: ignore[operator]
            self._data[key] = (value, expires)
            self._data.move_to_end(key)
            if self.maxsize is not None:
                while len(self._data) > self.maxsize:
                    self._data.popitem(last=False)
                    self._stats.evictions += 1

    def get_or_set(self, key: K, factory: Callable[[], V], ttl: float | None | object = _MISSING) -> V:
        """Return the cached value or compute, store and return ``factory()``.

        The factory runs while the cache lock is held, so concurrent callers
        asking for the same key compute it only once.
        """
        with self._lock:
            value = self.get(key, _MISSING)
            if value is _MISSING:
                value = factory()
                self.set(key, value, ttl)
            return value  # type: ignore[return-value]

    def delete(self, key: K) -> bool:
        """Remove ``key``; returns whether it was present."""
        with self._lock:
            return self._data.pop(key, _MISSING) is not _MISSING

    def clear(self) -> None:
        """Remove every entry (statistics are kept)."""
        with self._lock:
            self._data.clear()

    def purge_expired(self) -> int:
        """Drop all expired entries now and return how many were removed."""
        with self._lock:
            now = self._clock()
            stale = [key for key, (_, expires) in self._data.items() if self._expired(expires, now)]
            for key in stale:
                del self._data[key]
            self._stats.expirations += len(stale)
            return len(stale)

    def stats(self) -> CacheStats:
        """A copy of the current counters."""
        with self._lock:
            return dataclasses.replace(self._stats, size=len(self._data))

    def __contains__(self, key: object) -> bool:
        with self._lock:
            entry = self._data.get(key)  # type: ignore[call-overload]
            return entry is not None and not self._expired(entry[1], self._clock())

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


class _Unhashable:
    """Wrapper giving unhashable arguments a stable content-based identity."""

    __slots__ = ("digest",)

    def __init__(self, value: Any) -> None:
        self.digest = stable_hash(value, 32)

    def __hash__(self) -> int:
        return hash(self.digest)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Unhashable) and other.digest == self.digest


def _freeze(value: Any) -> Hashable:
    try:
        hash(value)
    except TypeError:
        return _Unhashable(value)
    return value


def make_key(args: tuple[Any, ...], kwargs: dict[str, Any], *, typed: bool = False) -> Hashable:
    """Default memoize key: positional args plus sorted keyword args.

    Unhashable values (lists, dicts) are keyed by a content hash, so calls
    with equal lists share an entry.  With ``typed`` ``1`` and ``1.0`` are
    cached separately.
    """
    key: tuple[Any, ...] = tuple(_freeze(a) for a in args)
    if kwargs:
        key += (_MISSING,) + tuple((name, _freeze(kwargs[name])) for name in sorted(kwargs))
    if typed:
        key += tuple(type(a) for a in args) + tuple(type(kwargs[name]) for name in sorted(kwargs))
    return key


def memoize(fn: F | None = None, *, maxsize: int | None = 128, ttl: float | None = None, key: Callable[..., Hashable] | None = None,
            typed: bool = False, cache: LRUCache | None = None, clock: Callable[[], float] = time.monotonic) -> Any:
    """Cache a function's results; usable bare (``@memoize``) or with options.

    ``key`` receives the call's arguments and returns the cache key, e.g.
    ``key=lambda user, **_: user.id``.  Exceptions are not cached.  The
    wrapper exposes ``cache``, ``cache_clear()`` and ``cache_info()``.
    """

    def decorate(func: F) -> F:
        store: LRUCache = cache if cache is not None else LRUCache(maxsize, ttl, clock=clock)
        build_key = key or (lambda *args, **kwargs: make_key(args, kwargs, typed=typed))

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            cache_key = build_key(*args, **kwargs)
            value = store.get(cache_key, _MISSING)
            if value is _MISSING:
                value = func(*args, **kwargs)
                store.set(cache_key, value)
            return value

        wrapper.cache = store  # type: ignore[attr-defined]
        wrapper.cache_clear = store.clear  # type: ignore[attr-defined]
        wrapper.cache_info = store.stats  # type: ignore[attr-defined]
        return wrapper  # type: ignore[return-value]

    return decorate(fn) if fn is not None else decorate


class DiskCache:
    """A directory of cached values that persists across processes.

    ``serializer`` is ``"json"`` (portable; JSON values only) or ``"pickle"``
    (any picklable object; only load caches you wrote yourself).  Keys may be
    any JSON-like value and are hashed with
    :func:`~pipewright.core.ids.stable_hash` into file names.  ``clock`` is
    wall-clock time because expiry must survive restarts.  Writes are atomic
    and corrupt entries are treated as misses.
    """

    _SUFFIX = {"json": ".json", "pickle": ".pkl"}

    def __init__(self, directory: str | os.PathLike[str], *, serializer: str = "json", default_ttl: float | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        if serializer not in self._SUFFIX:
            raise ConfigError(f"unknown serializer {serializer!r}; expected 'json' or 'pickle'", details={"serializer": serializer})
        if default_ttl is not None and default_ttl <= 0:
            raise ConfigError("default_ttl must be positive", details={"default_ttl": default_ttl})
        self.directory = Path(directory)
        self.serializer = serializer
        self.default_ttl = default_ttl
        self._clock = clock

    def path_for(self, key: Any) -> Path:
        """File that stores ``key``."""
        digest = stable_hash(key, 40)
        return self.directory / digest[:2] / (digest[2:] + self._SUFFIX[self.serializer])

    def _read(self, path: Path) -> tuple[float | None, Any]:
        if self.serializer == "json":
            envelope = json.loads(path.read_text(encoding="utf-8"))
            return envelope["expires"], envelope["value"]
        with open(path, "rb") as handle:
            expires, value = pickle.load(handle)
        return expires, value

    def get(self, key: Any, default: Any = None) -> Any:
        """Return the stored value, or ``default`` if missing, expired or unreadable."""
        path = self.path_for(key)
        try:
            expires, value = self._read(path)
        except FileNotFoundError:
            return default
        except _UNREADABLE:
            expires = -math.inf
        if expires is not None and self._clock() >= expires:
            self._remove(path)
            return default
        return value

    def set(self, key: Any, value: Any, ttl: float | None | object = _MISSING) -> Path:
        """Store ``value`` under ``key`` and return the entry's path."""
        lifetime = self.default_ttl if ttl is _MISSING else ttl
        if lifetime is not None and lifetime <= 0:  # type: ignore[operator]
            raise ConfigError("entry ttl must be positive", details={"ttl": lifetime})
        expires = None if lifetime is None else self._clock() + lifetime  # type: ignore[operator]
        path = self.path_for(key)
        if self.serializer == "json":
            try:
                payload = json.dumps({"key": repr(key), "expires": expires, "value": value}, sort_keys=True)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"value for key {key!r} is not JSON-serialisable: {exc}") from exc
            with atomic_write(path, "w", fsync=False) as handle:
                handle.write(payload)
        else:
            data = pickle.dumps((expires, value), protocol=pickle.HIGHEST_PROTOCOL)
            with atomic_write(path, "wb", fsync=False) as handle:
                handle.write(data)
        return path

    def get_or_set(self, key: Any, factory: Callable[[], Any], ttl: float | None | object = _MISSING) -> Any:
        """Return the cached value or compute and store ``factory()``."""
        value = self.get(key, _MISSING)
        if value is _MISSING:
            value = factory()
            self.set(key, value, ttl)
        return value

    def delete(self, key: Any) -> bool:
        """Remove ``key``; returns whether an entry existed."""
        return self._remove(self.path_for(key))

    def _remove(self, path: Path) -> bool:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
            return True
        return False

    def _entries(self) -> Iterator[Path]:
        if not self.directory.is_dir():
            return iter(())
        return self.directory.glob(f"??/*{self._SUFFIX[self.serializer]}")

    def __contains__(self, key: Any) -> bool:
        return self.get(key, _MISSING) is not _MISSING

    def __len__(self) -> int:
        return sum(1 for _ in self._entries())

    def clear(self) -> int:
        """Delete every entry; returns how many were removed."""
        return sum(self._remove(path) for path in list(self._entries()))

    def prune(self) -> int:
        """Delete expired and unreadable entries; returns how many were removed."""
        removed = 0
        now = self._clock()
        for path in list(self._entries()):
            try:
                expires, _ = self._read(path)
            except FileNotFoundError:
                continue
            except _UNREADABLE:
                expires = -math.inf
            if expires is not None and now >= expires:
                removed += self._remove(path)
        return removed
