"""Query and update nested JSON-like data with a JSONPath subset.

=========================  ======================================================
``$``                      the root (may be omitted: ``a.b`` means ``$.a.b``)
``.name``, ``['name']``    child member (the quoted form allows any characters)
``[0]``, ``[-1]``          list index (negative counts from the end)
``*``, ``[*]``             every member or element
``..name``, ``..*``        recursive descent
``[0,2]``, ``['a','b']``   union of indexes or names
``[1:5]``, ``[::2]``       slices with optional start, stop and step
``[?(@.price < 10)]``      filters: ``== != < <= > >=``, ``&& || !``, parentheses,
                           existence tests (``[?(@.isbn)]``) and ``$`` references
=========================  ======================================================

``get(order, "$.items[?(@.qty > 1)].sku")`` returns the first match;
``set_value(config, "$.servers[0].port", 8080)`` and ``delete`` update data
in place.
"""

from __future__ import annotations

import dataclasses
import functools
import operator
import re
from typing import Any, Callable, Iterator, Mapping, MutableMapping, MutableSequence, Sequence

from .errors import JSONPathError

__all__ = ["JSONPath", "JSONPathMatch", "compile_path", "delete", "format_path", "get", "get_all", "set_value"]

_MISSING = object()
_NAME_RE = re.compile(r"[A-Za-z_$][\w$-]*")
_INT_RE = re.compile(r"-?\d+")
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_COMPARISONS = (
    ("==", operator.eq), ("!=", operator.ne), ("<=", operator.le), (">=", operator.ge), ("<", operator.lt), (">", operator.gt),
)
PathKey = str | int
Hit = tuple[tuple[PathKey, ...], Any]
Predicate = Callable[[Any, Any], Any]


@dataclasses.dataclass(frozen=True)
class JSONPathMatch:
    """A located value: ``path`` holds the keys and indexes leading to it from the root."""

    path: tuple[PathKey, ...]
    value: Any

    @property
    def location(self) -> str:
        """Normalised path string such as ``$['items'][0]``."""
        return format_path(self.path)


def format_path(path: Sequence[PathKey]) -> str:
    """Render a key/index sequence as a normalised JSONPath."""
    parts = ["$"]
    for key in path:
        if isinstance(key, int):
            parts.append(f"[{key}]")
        else:
            parts.append("['" + key.replace("\\", "\\\\").replace("'", "\\'") + "']")
    return "".join(parts)
