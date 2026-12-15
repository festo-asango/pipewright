"""Loading plugins: extra components and commands from other packages.

Plugins come from two places:

* ``settings.plugin_paths``: dotted module names (``acme.pipewright_ext``),
  Python files (``plugins/geo.py``) or package directories, relative paths
  being resolved against the project directory;
* installed distributions advertising an entry point in the
  ``pipewright.plugins`` group.

Importing a plugin module registers its sources, sinks, transforms, rules
or functions in the core registries.  A module may also define
``register_cli(commands)``, called once with
:data:`pipewright.cli.registry.COMMANDS` so it can add subcommands with
:func:`pipewright.cli.registry.command`.  An entry point may name a module or
a callable; a callable is invoked without arguments.

Every failure is reported as a :class:`~pipewright.core.errors.PluginError`
naming the plugin and where it came from.
"""

from __future__ import annotations

import dataclasses
import importlib
import importlib.metadata
import importlib.util
import logging
import sys
import threading
import types
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..core.errors import PipewrightError, PluginError
from .registry import COMMANDS

log = logging.getLogger("pipewright.cli.plugins")

ENTRY_POINT_GROUP = "pipewright.plugins"
CLI_HOOK = "register_cli"

_lock = threading.Lock()
_activated: dict[str, "Plugin"] = {}


@dataclasses.dataclass(frozen=True)
class Plugin:
    """A plugin that was loaded into this process."""

    name: str
    origin: str
    module: str
    commands: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "origin": self.origin, "module": self.module, "commands": list(self.commands)}


def _is_path(spec: str) -> bool:
    return spec.endswith(".py") or "/" in spec or "\\" in spec or spec.startswith(".")


def _import_file(path: Path) -> types.ModuleType:
    """Import a single Python file under a module name derived from its stem."""
    module_name = f"pipewright_plugin_{path.stem.replace('-', '_')}"
    existing = sys.modules.get(module_name)
    if existing is not None and getattr(existing, "__file__", None) == str(path):
        return existing
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise PluginError(f"cannot import plugin file {path}", details={"plugin": str(path)})
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


def _import_directory(path: Path) -> types.ModuleType:
    """Import a package directory by putting its parent on ``sys.path``."""
    if not (path / "__init__.py").is_file():
        raise PluginError(f"plugin directory {path} is not a Python package (no __init__.py)", details={"plugin": str(path)})
    parent = str(path.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    return importlib.import_module(path.name)


def import_plugin_module(spec: str, *, base_dir: Path | None = None) -> types.ModuleType:
    """Import the module named or located by ``spec``."""
    if _is_path(spec):
        path = Path(spec).expanduser()
        if not path.is_absolute() and base_dir is not None:
            path = base_dir / path
        path = path.resolve()
        if not path.exists():
            raise PluginError(f"plugin path {spec!r} does not exist (looked at {path})", details={"plugin": spec})
        return _import_directory(path) if path.is_dir() else _import_file(path)
    return importlib.import_module(spec)


def _activate(name: str, origin: str, target: Any) -> Plugin:
    """Run the plugin's CLI hook (once per process) and describe it."""
    key = f"{origin}:{name}"
    with _lock:
        if key in _activated:
            return _activated[key]
    before = set(COMMANDS.names())
    if isinstance(target, types.ModuleType):
        hook = getattr(target, CLI_HOOK, None)
        if hook is not None:
            if not callable(hook):
                raise PluginError(f"plugin {name!r}: {CLI_HOOK} must be callable", details={"plugin": name})
            hook(COMMANDS)
        module = target.__name__
    elif callable(target):
        target()
        module = getattr(target, "__module__", "") or ""
    else:
        raise PluginError(
            f"plugin {name!r} must be a module or a callable, not {type(target).__name__}",
            details={"plugin": name, "origin": origin},
        )
    plugin = Plugin(name, origin, module, tuple(sorted(set(COMMANDS.names()) - before)))
    with _lock:
        _activated[key] = plugin
    log.debug("loaded plugin %s from %s (commands: %s)", name, origin, ", ".join(plugin.commands) or "none")
    return plugin


def _wrap(name: str, origin: str, exc: BaseException) -> PluginError:
    if isinstance(exc, PluginError):
        return exc
    reason = exc.message if isinstance(exc, PipewrightError) else f"{type(exc).__name__}: {exc}"
    error = PluginError(f"cannot load plugin {name!r} ({origin}): {reason}", details={"plugin": name, "origin": origin})
    error.__cause__ = exc
    return error


def load_path_plugins(specs: Iterable[str], *, base_dir: Path | None = None) -> list[Plugin]:
    """Load plugins listed in ``settings.plugin_paths``."""
    loaded = []
    for spec in specs:
        spec = str(spec).strip()
        if not spec:
            continue
        try:
            module = import_plugin_module(spec, base_dir=base_dir)
            loaded.append(_activate(spec, "plugin_paths", module))
        except Exception as exc:  # noqa: BLE001 - every failure is reported as a PluginError
            raise _wrap(spec, "plugin_paths", exc) from exc
    return loaded


def entry_points(group: str = ENTRY_POINT_GROUP) -> list[importlib.metadata.EntryPoint]:
    """Installed entry points of ``group``, de-duplicated by name."""
    seen: dict[str, importlib.metadata.EntryPoint] = {}
    for entry in importlib.metadata.entry_points(group=group):
        seen.setdefault(entry.name, entry)
    return [seen[name] for name in sorted(seen)]


def load_entry_point_plugins(group: str = ENTRY_POINT_GROUP, *, skip: Sequence[str] = ()) -> list[Plugin]:
    """Load every installed plugin advertised in the entry point ``group``."""
    loaded = []
    for entry in entry_points(group):
        if entry.name in skip:
            continue
        origin = f"entry point {entry.value}"
        try:
            loaded.append(_activate(entry.name, "entry_point", entry.load()))
        except Exception as exc:  # noqa: BLE001 - every failure is reported as a PluginError
            raise _wrap(entry.name, origin, exc) from exc
    return loaded


def load_plugins(
    paths: Iterable[str] = (),
    *,
    base_dir: Path | None = None,
    use_entry_points: bool = True,
    disabled: Sequence[str] = (),
) -> list[Plugin]:
    """Load configured plugin paths, then entry point plugins not in ``disabled``."""
    plugins = load_path_plugins(paths, base_dir=base_dir)
    if use_entry_points:
        plugins.extend(load_entry_point_plugins(skip=disabled))
    return plugins


def loaded_plugins() -> list[Plugin]:
    """Plugins activated so far in this process."""
    with _lock:
        return sorted(_activated.values(), key=lambda p: (p.origin, p.name))
