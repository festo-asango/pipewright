"""Argument helpers shared by the data commands.

* ``KEY=VALUE`` assignments (connector options, SQL parameters) with value
  coercion: ``true``/``false``, ``null``, numbers and JSON lists/objects are
  converted, everything else stays a string; dotted keys build nested
  options (``dialect.delimiter=;``).
* ``--table NAME=PATH`` specifications for SQL queries.
* Opening input data with :func:`pipewright.io.open_source`, turning a
  missing file into a "did you mean" error listing nearby files.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from ..core.errors import ConfigError, NotFoundError

if TYPE_CHECKING:
    from ..core.interfaces import Source
    from ..core.table import Table

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
_IDENTIFIER_RE = re.compile(r"[^0-9A-Za-z_]+")
_KEY_RE = re.compile(r"^[A-Za-z_][\w-]*(\.[A-Za-z_][\w-]*)*$")


def coerce_value(text: str) -> Any:
    """Interpret a command-line value.

    ``true``/``false`` (any case) become booleans, ``null``/``none`` ``None``,
    integers and floats numbers, text starting with ``[`` or ``{`` is parsed
    as JSON and quoted text loses its quotes (``'"007"'`` stays the string
    ``007``).  Anything else is returned unchanged.
    """
    stripped = text.strip()
    lowered = stripped.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    if lowered in ("null", "none"):
        return None
    if _INT_RE.match(stripped):
        return int(stripped)
    if _FLOAT_RE.match(stripped):
        return float(stripped)
    if stripped[:1] in ("[", "{"):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"invalid JSON value {text!r}: {exc.msg} at column {exc.colno}", details={"value": text}) from exc
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in "\"'":
        return stripped[1:-1]
    return text


def parse_assignments(items: Iterable[str] | None, *, what: str = "option", coerce: bool = True) -> dict[str, Any]:
    """Parse ``KEY=VALUE`` strings into a (possibly nested) dictionary.

    Later assignments win.  ``a.b=1`` sets ``{"a": {"b": 1}}``; assigning
    both ``a=1`` and ``a.b=2`` is rejected because ``a`` cannot be a value
    and a table at the same time.
    """
    result: dict[str, Any] = {}
    for item in items or ():
        key, sep, raw = item.partition("=")
        key = key.strip()
        if not sep or not key:
            raise ConfigError(f"{what} {item!r} must look like KEY=VALUE", details={"value": item})
        if not _KEY_RE.match(key):
            raise ConfigError(f"invalid {what} name {key!r}", details={"value": item})
        value = coerce_value(raw) if coerce else raw
        node = result
        *parents, leaf = key.split(".")
        for part in parents:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                raise ConfigError(f"{what} {part!r} is both a value and a group of options", details={"key": key})
            node = child
        if isinstance(node.get(leaf), dict) and not isinstance(value, dict):
            raise ConfigError(f"{what} {key!r} is both a value and a group of options", details={"key": key})
        node[leaf] = value
    return result


def table_name_for(path: str) -> str:
    """Derive a SQL table name from a file path (``data/Sales 2024.csv`` -> ``sales_2024``)."""
    stem = Path(path.rstrip("/\\")).name
    while Path(stem).suffix:
        stem = Path(stem).stem
    name = _IDENTIFIER_RE.sub("_", stem).strip("_").lower()
    if not name:
        raise ConfigError(f"cannot derive a table name from {path!r}; use NAME=PATH", details={"path": path})
    return name if not name[0].isdigit() else f"t_{name}"


def parse_table_specs(items: Iterable[str] | None) -> dict[str, str]:
    """Parse ``--table`` values: ``NAME=PATH`` or a bare path named after its file."""
    tables: dict[str, str] = {}
    for item in items or ():
        name, sep, path = item.partition("=")
        if sep and re.match(r"^[A-Za-z_]\w*$", name.strip()):
            name, path = name.strip(), path.strip()
        else:
            name, path = table_name_for(item), item
        if not path:
            raise ConfigError(f"table specification {item!r} has no path", details={"value": item})
        if name in tables and tables[name] != path:
            raise ConfigError(f"table name {name!r} is used for two paths; give one of them a NAME=", details={"table": name})
        tables[name] = path
    return tables


def split_list(text: str | None) -> list[str]:
    """Comma-separated values with surrounding blanks removed (``None`` -> ``[]``)."""
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def positive_int(text: str) -> int:
    """``argparse`` type accepting integers greater than zero."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value}")
    return value


def non_negative_int(text: str) -> int:
    """``argparse`` type accepting zero and positive integers."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a non-negative integer, got {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"expected a non-negative integer, got {value}")
    return value


def add_input_options(parser: argparse.ArgumentParser, *, flag: str = "--from") -> None:
    """``--from FORMAT`` and repeatable ``-I KEY=VALUE`` for reading data."""
    parser.add_argument(flag, dest="input_format", metavar="FORMAT", help="input format (default: from the file extension or content)")
    parser.add_argument(
        "-I", "--input-option", dest="input_options", action="append", default=[], metavar="KEY=VALUE",
        help="option for the input connector, e.g. delimiter=';' (repeatable)",
    )


def check_input_path(path: str) -> None:
    """Raise :class:`NotFoundError` for a local path that does not exist.

    URLs, globs and existing paths pass.  The error suggests the closest
    file name in the same directory, which catches most typos.
    """
    from ..io.paths import has_glob, is_url

    if is_url(path) or has_glob(path) or path.startswith("file://"):
        return
    target = Path(path).expanduser()
    if target.exists():
        return
    parent = target.parent if str(target.parent) else Path(".")
    siblings: list[str] = []
    if parent.is_dir():
        siblings = [os.fspath(parent / entry.name) if str(target.parent) != "." else entry.name for entry in parent.iterdir()]
    raise NotFoundError("file", path, siblings)


def open_input(path: str, fmt: str | None = None, options: Mapping[str, Any] | None = None) -> "Source":
    """Create a source for ``path`` after checking that it exists."""
    from ..io import open_source

    check_input_path(path)
    return open_source(path, fmt, **dict(options or {}))


def read_input(path: str, fmt: str | None = None, options: Mapping[str, Any] | None = None, *, limit: int | None = None) -> "Table":
    """Read ``path`` into a table; with ``limit`` only the first rows are read where possible."""
    source = open_input(path, fmt, options)
    if limit is None:
        return source.read()
    for batch in source.iter_batches(max(limit, 1)):
        return batch.head(limit)
    from ..core.table import Table

    schema = source.schema()
    return Table.empty(schema)


def input_from_args(args: argparse.Namespace, path: str, *, limit: int | None = None) -> "Table":
    """Read ``path`` using the ``--from`` / ``-I`` options parsed into ``args``."""
    options = parse_assignments(getattr(args, "input_options", None), what="input option")
    return read_input(path, getattr(args, "input_format", None), options, limit=limit)
