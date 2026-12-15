"""Resolving and invoking the components behind pipeline steps.

Components are looked up by name in the registries of
:mod:`pipewright.core.registry`; this module never imports the packages
that provide them.  :func:`load_builtin_components` imports those packages
opportunistically so their registrations happen, and tolerates any of them
being absent.

``validate`` steps accept either a transform (for example the ``validate``
transform registered by :mod:`pipewright.validate`) or a single rule from
:data:`~pipewright.core.registry.RULES`.  The reserved option ``on_failure``
(``"fail"`` or ``"warn"``) decides whether a failed validation stops the
step or only records warnings.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import logging
import threading
from typing import Any, Callable, Mapping, Sequence

from ..core.errors import ConfigError, NotFoundError, PipelineError, PipewrightError, ValidationFailed, suggest
from ..core.interfaces import Configurable, MultiInputTransform, Sink, Source, Transform, WriteResult
from ..core.registry import RULES, SINKS, SOURCES, TRANSFORMS, Registry
from ..core.table import Table
from .builder import StepFunction, normalize_result, resolve_function
from .step import Step, StepKind

log = logging.getLogger("pipewright.pipeline")

OPTIONAL_PACKAGES = ("pipewright.io", "pipewright.transforms", "pipewright.validate", "pipewright.sql")
VALIDATE_ON_FAILURE = ("fail", "warn")

_loaded: dict[str, bool] = {}
_load_lock = threading.Lock()


def load_builtin_components(*, force: bool = False) -> dict[str, bool]:
    """Import the packages that register built-in components.

    Returns ``{package: imported}``.  Packages that are not installed are
    skipped silently; a package whose registrations clash with components
    registered earlier is skipped with a warning.  Successful imports are
    remembered unless ``force`` is given; failed ones are retried next time.
    """
    with _load_lock:
        for package in OPTIONAL_PACKAGES:
            if _loaded.get(package) and not force:
                continue
            try:
                importlib.import_module(package)
            except ImportError as exc:
                log.debug("component package %s not available: %s", package, exc)
                _loaded[package] = False
            except PipewrightError as exc:
                log.warning("component package %s could not register its components: %s", package, exc)
                _loaded[package] = False
            else:
                _loaded[package] = True
        return {package: _loaded.get(package, False) for package in OPTIONAL_PACKAGES}
