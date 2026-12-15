"""Per-column display formats.

A :class:`ColumnFormat` turns cell values into strings and says how the
column is aligned.  Formats are resolved per table from, in order of
precedence:

1. explicit overrides passed to a table block (a :class:`ColumnFormat`, a
   format spec string, a callable or a dict of options),
2. ``format`` / ``align`` keys in the field's metadata,
3. defaults inferred from the column's :class:`~pipewright.core.types.DataType`.

Format spec strings use a small ``kind[:arg[:arg]]`` language, for example
``"number:2"``, ``"percent:1"``, ``"currency:EUR"``, ``"compact"``,
``"date:%d %b %Y"``, ``"duration:clock"`` or ``"bool:yes/no"``.  A spec
containing ``{`` is used as a :meth:`str.format` template (``"{:.3e}"``).
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import decimal
import json
import math
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..core.errors import ColumnNotFoundError, ConfigError
from ..core.schema import Field, Schema
from ..core.types import DataType, is_null, type_of
from . import numfmt, timefmt
from .textutil import Alignment, truncate

Formatter = Callable[[Any], str]

MAX_INFERRED_DECIMALS = 4
