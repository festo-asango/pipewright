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
