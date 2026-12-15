"""Lazy attribute exports for packages (PEP 562).

A package ``__init__`` that re-exports many names from its submodules would
normally import all of them up front.  :func:`lazy_exports` instead returns
``__getattr__`` and ``__dir__`` functions that import a submodule only when
one of its names is first accessed::

    __getattr__, __dir__ = lazy_exports(__name__, {"Join": "join", "Filter": "filtering"})

Names are cached in the package namespace after the first lookup, so the
cost is paid once.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from typing import Any, Callable, Iterable, Mapping

from .registry import Registry


def lazy_exports(
    package: str, exports: Mapping[str, str]
) -> tuple[Callable[[str], Any], Callable[[], list[str]]]:
    """Build module-level ``__getattr__``/``__dir__`` for ``package``.

    ``exports`` maps each public name to the submodule (relative to the
    package, e.g. ``"join"`` or ``"functions.strings"``) that defines it.  A
    value of the form ``"module:attr"`` exports ``attr`` under a different name.
    """

    def __getattr__(name: str) -> Any:
        target = exports.get(name)
        if target is None:
            # Submodules stay reachable as attributes (``package.submodule``).
            if not name.startswith("__") and importlib.util.find_spec(f"{package}.{name}") is not None:
                return importlib.import_module(f"{package}.{name}")
            raise AttributeError(f"module {package!r} has no attribute {name!r}")
        module_name, _, attr = target.partition(":")
        module = importlib.import_module(f"{package}.{module_name}")
        value = getattr(module, attr or name)
        setattr(sys.modules[package], name, value)
        return value

    def __dir__() -> list[str]:
        namespace = vars(sys.modules[package])
        return sorted(set(namespace) | set(exports))

    return __getattr__, __dir__


def load_all(package: str, exports: Mapping[str, str]) -> None:
    """Resolve every lazy export of ``package`` (useful for introspection)."""
    module = sys.modules[package]
    for name in exports:
        getattr(module, name)


def declare_components(
    package: str,
    registry: Registry[Any],
    modules: Mapping[str, Iterable[str | tuple[str, Iterable[str]]]],
) -> None:
    """Declare the components each submodule of ``package`` registers.

    ``modules`` maps a submodule name (relative to ``package``) to the names
    it registers in ``registry``; a name may be given as ``(name, aliases)``.
    The submodule is imported the first time one of its names is looked up.
    """
    for module, names in modules.items():
        registry.declare(f"{package}.{module}", names)
