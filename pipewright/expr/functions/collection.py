"""List, map and JSON functions.

Positions in ``element_at`` and ``array_slice`` are 1-based as in SQL (the
``a[i]`` operator is 0-based).  Functions taking a map also accept a JSON
object string, and ``json_get`` navigates nested structures with paths such
as ``'customer.address.city'``, ``'items[0].sku'`` or ``'$.items.0.sku'``.
"""

from __future__ import annotations

import decimal
import json
import re
from typing import Any

from ...core.errors import ExpressionError
from ...core.types import DataType
from ..runtime import eq, in_list, to_text
from .base import constant_string, scalar

_LIST = DataType.LIST


def _as_list(value: Any, name: str) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ExpressionError(f"{name}() expects a list, got {type(value).__name__}")


def _as_map(value: Any, name: str) -> dict[Any, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ExpressionError(f"{name}() could not decode JSON: {exc.msg} at character {exc.pos}") from None
        if isinstance(decoded, dict):
            return decoded
    raise ExpressionError(f"{name}() expects a map or JSON object, got {type(value).__name__}")


def _position(index: Any, size: int, name: str) -> int | None:
    """Translate a 1-based (negative from the end) position into a list index."""
    if isinstance(index, bool) or not isinstance(index, int):
        raise ExpressionError(f"{name}() position must be an integer, got {index!r}")
    if index == 0:
        raise ExpressionError(f"{name}() positions start at 1 (use -1 for the last element)")
    resolved = index - 1 if index > 0 else size + index
    return resolved if 0 <= resolved < size else None


@scalar("len", "value:sized", returns=DataType.INT, category="collection", aliases=("size", "cardinality"))
def len_(value: Any) -> int:
    """Number of elements of a list or map, characters of a string or bytes of a binary value."""
    try:
        return len(value)
    except TypeError:
        raise ExpressionError(f"len() is not defined for {type(value).__name__} values") from None


@scalar("array_length", "values:list", returns=DataType.INT, category="collection")
def array_length(values: Any) -> int:
    """Number of elements of a list."""
    return len(_as_list(values, "array_length"))


@scalar("element_at", "container:any", "position:any", returns=DataType.ANY, category="collection")
def element_at(container: Any, position: Any) -> Any:
    """Element at a 1-based position of a list (negative counts from the end), or a map value by key."""
    if isinstance(container, dict):
        return container.get(position)
    items = _as_list(container, "element_at")
    index = _position(position, len(items), "element_at")
    return None if index is None else items[index]


@scalar("array_contains", "values:list", "item:any", returns=DataType.BOOL, category="collection", propagate_nulls=False)
def array_contains(values: Any, item: Any) -> bool | None:
    """True if the list contains ``item``; null if not found but the list contains nulls."""
    if values is None:
        return None
    return in_list(item, _as_list(values, "array_contains"))


@scalar(
    "array_join",
    "values:list",
    "separator:text?",
    "null_text:text?",
    returns=DataType.STRING,
    category="collection",
    propagate_nulls=False,
)
def array_join(values: Any, separator: Any = ",", null_text: Any = None) -> str | None:
    """Join list elements as text; nulls are skipped unless ``null_text`` is given."""
    if values is None:
        return None
    sep = "," if separator is None else to_text(separator)
    parts = []
    for item in _as_list(values, "array_join"):
        if item is None:
            if null_text is not None:
                parts.append(to_text(null_text))
        else:
            parts.append(to_text(item))
    return sep.join(parts)


@scalar("array_slice", "values:list", "start:int", "length:int?", returns=_LIST, category="collection")
def array_slice(values: Any, start: Any, length: Any = None) -> list[Any]:
    """Sub-list from a 1-based ``start`` (negative counts from the end), optionally ``length`` long."""
    items = _as_list(values, "array_slice")
    if isinstance(start, bool) or not isinstance(start, int) or start == 0:
        raise ExpressionError(f"array_slice() start must be a non-zero integer, got {start!r}")
    begin = start - 1 if start > 0 else max(len(items) + start, 0)
    if length is None:
        return items[begin:]
    if isinstance(length, bool) or not isinstance(length, int) or length < 0:
        raise ExpressionError(f"array_slice() length must be a non-negative integer, got {length!r}")
    return items[begin:begin + length]


@scalar("array_distinct", "values:list", returns=_LIST, category="collection")
def array_distinct(values: Any) -> list[Any]:
    """Elements with duplicates removed, keeping the first occurrence."""
    result: list[Any] = []
    seen: set[Any] = set()
    for item in _as_list(values, "array_distinct"):
        try:
            key = (type(item), item)
            if key in seen:
                continue
            seen.add(key)
        except TypeError:
            if any(type(existing) is type(item) and eq(existing, item) for existing in result):
                continue
        result.append(item)
    return result
