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
