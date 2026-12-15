"""Name-based registries for pluggable components.

Connectors, transforms, expression functions, validation rules and report
renderers are all looked up by name at runtime (for example from a pipeline
config file).  Each kind has its own :class:`Registry` instance; plugins add
entries with the :meth:`Registry.register` decorator.

Entries may also be declared *lazily* with :meth:`Registry.add_lazy`: the
registry then only knows the name and the module that defines it, and imports
that module the first time the entry is looked up.  Packages use this so that
importing ``pipewright.transforms`` (or running ``pipewright --help``) does not
import dozens of modules that a given pipeline never uses.
"""

from __future__ import annotations

import importlib
import threading
from typing import Any, Callable, Generic, Iterable, Iterator, TypeVar, overload

from .errors import DuplicateError, NotFoundError, PluginError

T = TypeVar("T")


class LazyEntry:
    """Placeholder for a component whose defining module is not imported yet."""

    __slots__ = ("module",)

    def __init__(self, module: str) -> None:
        self.module = module

    def __repr__(self) -> str:
        return f"LazyEntry({self.module!r})"


class Registry(Generic[T]):
    """Thread-safe mapping of case-insensitive names (and aliases) to objects."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self._entries: dict[str, T] = {}
        self._aliases: dict[str, str] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _key(name: str) -> str:
        return name.strip().lower().replace("-", "_")

    def add(self, name: str, obj: T, *, aliases: tuple[str, ...] | list[str] = (), replace: bool = False) -> T:
        """Register ``obj`` under ``name``.

        A lazily declared entry with the same name is upgraded in place, which
        is what happens when its defining module is finally imported.
        """
        key = self._key(name)
        with self._lock:
            current = self._entries.get(key)
            upgrading = isinstance(current, LazyEntry)
            if not replace and not upgrading and (key in self._entries or key in self._aliases):
                raise DuplicateError(f"{self.kind} {name!r} is already registered", details={"kind": self.kind})
            self._entries[key] = obj
            self._aliases.pop(key, None)
            for alias in aliases:
                alias_key = self._key(alias)
                taken = alias_key in self._entries or alias_key in self._aliases
                if not replace and taken and self._aliases.get(alias_key) != key:
                    raise DuplicateError(f"{self.kind} alias {alias!r} is already registered")
                self._aliases[alias_key] = key
        return obj
