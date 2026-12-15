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


def _sortable(items: list[Any], name: str) -> list[Any]:
    present = [item for item in items if item is not None]
    try:
        return sorted(present)
    except TypeError:
        kinds = sorted({type(item).__name__ for item in present})
        raise ExpressionError(f"{name}() cannot order a list mixing {', '.join(kinds)}") from None


@scalar("array_sort", "values:list", "descending:bool?", returns=_LIST, category="collection")
def array_sort(values: Any, descending: Any = False) -> list[Any]:
    """Sorted copy of a list; nulls go last."""
    items = _as_list(values, "array_sort")
    ordered = _sortable(items, "array_sort")
    if descending:
        ordered.reverse()
    return ordered + [None] * (len(items) - len(ordered))


@scalar("array_min", "values:list", returns=DataType.ANY, category="collection")
def array_min(values: Any) -> Any:
    """Smallest non-null element (null for an empty list)."""
    ordered = _sortable(_as_list(values, "array_min"), "array_min")
    return ordered[0] if ordered else None


@scalar("array_max", "values:list", returns=DataType.ANY, category="collection")
def array_max(values: Any) -> Any:
    """Largest non-null element (null for an empty list)."""
    ordered = _sortable(_as_list(values, "array_max"), "array_max")
    return ordered[-1] if ordered else None


def _numbers(values: Any, name: str) -> list[Any]:
    numbers = [item for item in _as_list(values, name) if item is not None]
    for item in numbers:
        if isinstance(item, bool) or not isinstance(item, (int, float, decimal.Decimal)):
            raise ExpressionError(f"{name}() needs numeric elements, found {type(item).__name__} {item!r}")
    return numbers


@scalar("array_sum", "values:list", returns=DataType.ANY, category="collection")
def array_sum(values: Any) -> Any:
    """Sum of the non-null numeric elements (0 for an empty list)."""
    numbers = _numbers(values, "array_sum")
    if any(isinstance(n, decimal.Decimal) for n in numbers) and any(isinstance(n, float) for n in numbers):
        numbers = [float(n) for n in numbers]
    return sum(numbers)


@scalar("array_avg", "values:list", returns=DataType.FLOAT, category="collection")
def array_avg(values: Any) -> float | None:
    """Mean of the non-null numeric elements (null for an empty list)."""
    numbers = _numbers(values, "array_avg")
    return sum(float(n) for n in numbers) / len(numbers) if numbers else None


@scalar("array_position", "values:list", "item:any", returns=DataType.INT, category="collection")
def array_position(values: Any, item: Any) -> int | None:
    """1-based position of the first element equal to ``item``, null if absent."""
    for index, element in enumerate(_as_list(values, "array_position"), start=1):
        if element is not None and eq(element, item) is True:
            return index
    return None


@scalar("array_remove", "values:list", "item:any", returns=_LIST, category="collection")
def array_remove(values: Any, item: Any) -> list[Any]:
    """Copy of the list without the elements equal to ``item``."""
    return [element for element in _as_list(values, "array_remove") if element is None or eq(element, item) is not True]


@scalar("array_append", "values:list", "item:any", returns=_LIST, category="collection", propagate_nulls=False)
def array_append(values: Any, item: Any) -> list[Any] | None:
    """Copy of the list with ``item`` (which may be null) added at the end."""
    if values is None:
        return None
    return [*_as_list(values, "array_append"), item]


@scalar("flatten", "values:list", returns=_LIST, category="collection")
def flatten(values: Any) -> list[Any]:
    """Concatenate a list of lists into one list (one level deep)."""
    result: list[Any] = []
    for item in _as_list(values, "flatten"):
        if isinstance(item, (list, tuple)):
            result.extend(item)
        elif item is not None:
            result.append(item)
    return result


@scalar("map_from_entries", "entries:list", returns=DataType.MAP, category="collection")
def map_from_entries(entries: Any) -> dict[Any, Any]:
    """Build a map from ``[key, value]`` pairs; later keys win."""
    result: dict[Any, Any] = {}
    for entry in _as_list(entries, "map_from_entries"):
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise ExpressionError(f"map_from_entries() expects [key, value] pairs, got {entry!r}")
        try:
            result[entry[0]] = entry[1]
        except TypeError:
            raise ExpressionError(f"map_from_entries() key {entry[0]!r} is not usable as a map key") from None
    return result


@scalar("keys", "mapping:map", returns=_LIST, category="collection", aliases=("map_keys",))
def keys(mapping: Any) -> list[Any]:
    """Keys of a map in insertion order."""
    return list(_as_map(mapping, "keys").keys())


@scalar("values", "mapping:map", returns=_LIST, category="collection", aliases=("map_values",))
def values(mapping: Any) -> list[Any]:
    """Values of a map in insertion order."""
    return list(_as_map(mapping, "values").values())


@scalar("map_get", "mapping:map", "key:any", "default:any?", returns=DataType.ANY, category="collection", propagate_nulls=False)
def map_get(mapping: Any, key: Any, default: Any = None) -> Any:
    """Value stored under ``key``, or ``default`` (null) when missing."""
    if mapping is None or key is None:
        return default
    found = _as_map(mapping, "map_get")
    try:
        return found.get(key, default)
    except TypeError:
        raise ExpressionError(f"map_get() key {key!r} is not usable as a map key") from None


_PATH_TOKEN = re.compile(r"\[(-?\d+)\]|\[(['\"])(.*?)\2\]|([^.\[\]]+)")


def parse_path(path: str) -> list[str | int]:
    """Split a JSON path (``a.b[0]``, ``$.a.0``, ``a['x.y']``) into keys and indexes."""
    text = path.strip()
    if text.startswith("$"):
        text = text[1:].lstrip(".")
    steps: list[str | int] = []
    position = 0
    while position < len(text):
        if text[position] == ".":
            position += 1
            continue
        match = _PATH_TOKEN.match(text, position)
        if not match:
            raise ExpressionError(f"invalid JSON path {path!r} at character {position}")
        index, _, quoted, name = match.groups()
        if index is not None:
            steps.append(int(index))
        elif quoted is not None:
            steps.append(quoted)
        else:
            steps.append(int(name) if name.lstrip("-").isdigit() else name)
        position = match.end()
    return steps


def _check_path(args: list[Any]) -> str | None:
    path = constant_string(args, 1)
    if path is None:
        return None
    try:
        parse_path(path)
    except ExpressionError as exc:
        return exc.message
    return None


@scalar("json_get", "document:any", "path:string", returns=DataType.ANY, category="collection", aliases=("json_extract",), validator=_check_path)
def json_get(document: Any, path: str) -> Any:
    """Value at ``path`` inside a map/list or a JSON string; null when any step is missing."""
    current: Any = document
    if isinstance(current, str):
        try:
            current = json.loads(current)
        except json.JSONDecodeError:
            return None
    for step in parse_path(path):
        if isinstance(current, dict):
            current = current.get(step if step in current else str(step))
        elif isinstance(current, list) and isinstance(step, int):
            current = current[step] if -len(current) <= step < len(current) else None
        else:
            return None
        if current is None:
            return None
    return current


@scalar("parse_json", "text:string", returns=DataType.ANY, category="collection", aliases=("json_parse",))
def parse_json(text: Any) -> Any:
    """Decode a JSON document; raises on invalid JSON."""
    try:
        return json.loads(to_text(text))
    except json.JSONDecodeError as exc:
        raise ExpressionError(f"parse_json(): {exc.msg} at character {exc.pos}") from None


@scalar("to_json", "value:any", returns=DataType.STRING, category="collection", propagate_nulls=False)
def to_json(value: Any) -> str:
    """Encode a value as compact JSON (dates as ISO strings, null as ``null``)."""
    return json.dumps(value, default=lambda v: v.isoformat() if hasattr(v, "isoformat") else str(v), separators=(",", ":"))
