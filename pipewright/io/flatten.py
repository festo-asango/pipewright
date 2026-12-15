"""Navigating and flattening nested JSON-like documents.

``flatten_record({"a": {"b": 1}})`` gives ``{"a.b": 1}`` and
:func:`unflatten_record` reverses it.  :func:`get_dotted` follows a records
path such as ``data.items`` or ``results.0.rows`` into a parsed document.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from ..core.errors import ConfigError, ConnectorError

_LIST_POLICIES = ("keep", "json", "index")


def split_path(path: str | None, sep: str = ".") -> list[str]:
    """Split a dotted path; an empty path or ``None`` means the document root."""
    if path is None:
        return []
    path = path.strip()
    if path in ("", "$", sep):
        return []
    if path.startswith("$" + sep):
        path = path[2:]
    return [part for part in path.split(sep)]


def get_dotted(document: Any, path: str | None, *, sep: str = ".", default: Any = ...) -> Any:
    """Follow ``path`` through nested mappings and lists.

    List elements are addressed by integer position; ``*`` maps the rest of
    the path over every element of a list and concatenates list results.
    Raises :class:`ConnectorError` when the path does not exist and no
    ``default`` was given.
    """
    node = document
    parts = split_path(path, sep)
    for position, part in enumerate(parts):
        if part == "*" and isinstance(node, list):
            rest = sep.join(parts[position + 1:])
            collected: list[Any] = []
            for item in node:
                value = get_dotted(item, rest, sep=sep, default=None) if rest else item
                if isinstance(value, list):
                    collected.extend(value)
                elif value is not None:
                    collected.append(value)
            return collected
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        elif isinstance(node, list) and _is_index(part, len(node)):
            node = node[int(part)]
        else:
            if default is not ...:
                return default
            walked = sep.join(parts[:position]) or "<root>"
            keys = sorted(node)[:20] if isinstance(node, Mapping) else None
            raise ConnectorError(
                f"records path {path!r} not found: {part!r} is missing under {walked}",
                details={"path": path, "available": keys} if keys is not None else {"path": path},
            )
    return node


def _is_index(part: str, length: int) -> bool:
    try:
        index = int(part)
    except ValueError:
        return False
    return -length <= index < length


def flatten_record(
    record: Mapping[str, Any],
    *,
    sep: str = ".",
    max_depth: int | None = None,
    lists: str = "keep",
) -> dict[str, Any]:
    """Flatten nested mappings into ``parent.child`` keys.

    ``max_depth`` limits how many levels are expanded (deeper mappings stay as
    values).  ``lists`` decides what happens to lists: ``keep`` them as
    values, serialise them as ``json`` text, or expand them by ``index``
    (``tags.0``, ``tags.1``).  Empty mappings are kept as values so no key
    disappears.
    """
    if lists not in _LIST_POLICIES:
        raise ConfigError(f"invalid list policy {lists!r}; expected one of {', '.join(_LIST_POLICIES)}")
    if max_depth is not None and max_depth < 0:
        raise ConfigError("max_depth must not be negative")
    result: dict[str, Any] = {}

    def visit(value: Any, prefix: str, depth: int) -> None:
        can_descend = max_depth is None or depth < max_depth
        if isinstance(value, Mapping) and value and can_descend and prefix:
            for key, child in value.items():
                visit(child, f"{prefix}{sep}{key}", depth + 1)
        elif isinstance(value, list) and lists == "index" and value and can_descend:
            for index, child in enumerate(value):
                visit(child, f"{prefix}{sep}{index}", depth + 1)
        elif isinstance(value, list) and lists == "json":
            result[prefix] = json.dumps(value, default=str)
        else:
            if prefix in result:
                raise ConnectorError(f"flattening produced the key {prefix!r} twice", details={"key": prefix})
            result[prefix] = value

    for key, value in record.items():
        visit(value, str(key), 0)
    return result


def unflatten_record(row: Mapping[str, Any], *, sep: str = ".") -> dict[str, Any]:
    """Rebuild nested mappings from ``parent.child`` keys.

    Raises :class:`ConnectorError` when a key is both a value and a parent
    (``a`` and ``a.b``).
    """
    result: dict[str, Any] = {}
    for key, value in row.items():
        parts = str(key).split(sep)
        node = result
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                raise ConnectorError(f"cannot nest {key!r}: {part!r} already holds a value", details={"key": key})
            node = child
        leaf = parts[-1]
        if leaf in node and isinstance(node[leaf], dict):
            raise ConnectorError(f"cannot nest {key!r}: it is also a parent of other columns", details={"key": key})
        node[leaf] = value
    return result


def set_dotted(document: dict[str, Any], path: str | None, value: Any, *, sep: str = ".") -> dict[str, Any]:
    """Return ``document`` with ``value`` placed at ``path`` (``None`` replaces the root)."""
    parts = split_path(path, sep)
    if not parts:
        return value
    node = document
    for part in parts[:-1]:
        node = node.setdefault(part, {})
        if not isinstance(node, dict):
            raise ConfigError(f"cannot place records at {path!r}: {part!r} is not an object")
    node[parts[-1]] = value
    return document
