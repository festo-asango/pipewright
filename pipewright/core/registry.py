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

    def add_lazy(self, name: str, module: str, *, aliases: Iterable[str] = ()) -> None:
        """Declare that importing ``module`` registers ``name`` (and ``aliases``).

        Declarations for names that are already registered are ignored, so it
        is harmless if the module happened to be imported first.
        """
        key = self._key(name)
        with self._lock:
            if key not in self._entries and key not in self._aliases:
                self._entries[key] = LazyEntry(module)  # type: ignore[assignment]
            for alias in aliases:
                alias_key = self._key(alias)
                if alias_key not in self._entries and alias_key not in self._aliases:
                    self._aliases[alias_key] = key

    def declare(self, module: str, names: Iterable[str | tuple[str, Iterable[str]]]) -> None:
        """Bulk form of :meth:`add_lazy` for one module.

        Each item is a name or a ``(name, aliases)`` pair.
        """
        for item in names:
            if isinstance(item, str):
                self.add_lazy(item, module)
            else:
                name, aliases = item
                self.add_lazy(name, module, aliases=aliases)

    def _load(self, key: str) -> T:
        entry = self._entries[key]
        if not isinstance(entry, LazyEntry):
            return entry
        try:
            importlib.import_module(entry.module)
        except ImportError as exc:
            raise PluginError(
                f"cannot load {self.kind} {key!r} from {entry.module}: {exc}",
                details={"kind": self.kind, "module": entry.module},
            ) from exc
        with self._lock:
            loaded = self._entries.get(key)
        if isinstance(loaded, LazyEntry) or loaded is None:
            raise PluginError(
                f"module {entry.module} did not register {self.kind} {key!r}",
                details={"kind": self.kind, "module": entry.module},
            )
        return loaded

    def is_loaded(self, name: str) -> bool:
        """True if the entry's defining module has been imported."""
        with self._lock:
            return not isinstance(self._entries[self._resolve(name)], LazyEntry)

    def module_of(self, name: str) -> str | None:
        """Module that defines (or will define) ``name``, if known."""
        with self._lock:
            entry = self._entries[self._resolve(name)]
        if isinstance(entry, LazyEntry):
            return entry.module
        return getattr(entry, "__module__", None) or getattr(type(entry), "__module__", None)

    @overload
    def register(self, name: str | None = None, *, aliases: tuple[str, ...] = (), replace: bool = False) -> Callable[[T], T]: ...

    @overload
    def register(self, name: T) -> T: ...  # type: ignore[overload-overlap]

    def register(self, name: Any = None, *, aliases: tuple[str, ...] = (), replace: bool = False) -> Any:
        """Decorator registering a class or function.

        The name defaults to the object's ``name`` attribute, then to its
        ``__name__``.  Usable bare (``@reg.register``) or called
        (``@reg.register("csv", aliases=("tsv",))``).
        """
        if name is not None and not isinstance(name, str):
            obj = name
            self.add(_default_name(obj), obj)
            return obj

        def decorator(obj: T) -> T:
            return self.add(name or _default_name(obj), obj, aliases=aliases, replace=replace)

        return decorator

    def remove(self, name: str) -> None:
        key = self._resolve(name)
        with self._lock:
            self._entries.pop(key, None)
            for alias, target in list(self._aliases.items()):
                if target == key:
                    del self._aliases[alias]

    def _resolve(self, name: str) -> str:
        key = self._key(name)
        if key in self._entries:
            return key
        if key in self._aliases:
            return self._aliases[key]
        raise NotFoundError(self.kind, name, self.names())

    def get(self, name: str) -> T:
        with self._lock:
            key = self._resolve(name)
        return self._load(key)

    def find(self, name: str) -> T | None:
        try:
            return self.get(name)
        except NotFoundError:
            return None

    def canonical_name(self, name: str) -> str:
        return self._resolve(name)

    def aliases_of(self, name: str) -> list[str]:
        key = self._resolve(name)
        return sorted(a for a, target in self._aliases.items() if target == key)

    def names(self) -> list[str]:
        return sorted(self._entries)

    def items(self) -> list[tuple[str, T]]:
        """All entries, importing any lazily declared ones."""
        return [(key, self._load(key)) for key in self.names()]

    def load_all(self) -> None:
        """Import every lazily declared entry."""
        for key in self.names():
            self._load(key)

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        key = self._key(name)
        return key in self._entries or key in self._aliases

    def __iter__(self) -> Iterator[str]:
        return iter(self.names())

    def __len__(self) -> int:
        return len(self._entries)

    def __repr__(self) -> str:
        return f"<Registry {self.kind}: {len(self)} entries>"

    def snapshot(self) -> "RegistrySnapshot[T]":
        """Capture state so tests can restore it after registering fixtures."""
        with self._lock:
            return RegistrySnapshot(self, dict(self._entries), dict(self._aliases))


class RegistrySnapshot(Generic[T]):
    def __init__(self, registry: Registry[T], entries: dict[str, T], aliases: dict[str, str]) -> None:
        self._registry = registry
        self._entries = entries
        self._aliases = aliases

    def restore(self) -> None:
        with self._registry._lock:
            current = self._registry._entries
            entries = dict(self._entries)
            # Keep lazy entries that were loaded meanwhile: their modules are
            # imported now and would not register them a second time.
            for key, value in entries.items():
                if isinstance(value, LazyEntry) and key in current and not isinstance(current[key], LazyEntry):
                    entries[key] = current[key]
            self._registry._entries = entries
            self._registry._aliases = dict(self._aliases)

    def __enter__(self) -> "RegistrySnapshot[T]":
        return self

    def __exit__(self, *exc: object) -> None:
        self.restore()


def _default_name(obj: Any) -> str:
    name = getattr(obj, "name", None)
    if isinstance(name, str) and name:
        return name
    return getattr(obj, "__name__", type(obj).__name__)


#: Source and sink classes, keyed by format name (``csv``, ``jsonl``...).
SOURCES: Registry[Any] = Registry("source")
SINKS: Registry[Any] = Registry("sink")
#: Transform classes keyed by operation name (``filter``, ``join``...).
TRANSFORMS: Registry[Any] = Registry("transform")
#: Scalar functions callable from expressions and SQL.
FUNCTIONS: Registry[Any] = Registry("function")
#: Aggregate function factories (``sum``, ``avg``...).
AGGREGATES: Registry[Any] = Registry("aggregate")
#: Validation rule classes (``not_null``, ``unique``...).
RULES: Registry[Any] = Registry("rule")
#: Report renderers keyed by output format (``text``, ``markdown``, ``html``).
RENDERERS: Registry[Any] = Registry("renderer")

ALL_REGISTRIES: dict[str, Registry[Any]] = {
    "source": SOURCES,
    "sink": SINKS,
    "transform": TRANSFORMS,
    "function": FUNCTIONS,
    "aggregate": AGGREGATES,
    "rule": RULES,
    "renderer": RENDERERS,
}
