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
