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
