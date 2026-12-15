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
