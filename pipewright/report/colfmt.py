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


def format_value(value: Any) -> str:
    """Generic human-readable rendering of any cell value (nulls become ``""``)."""
    if is_null(value):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, decimal.Decimal)):
        return numfmt.format_number(value)
    if isinstance(value, _dt.datetime):
        return timefmt.format_datetime(value)
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, _dt.time):
        return value.isoformat(timespec="seconds" if not value.microsecond else "milliseconds")
    if isinstance(value, _dt.timedelta):
        return timefmt.format_duration(value)
    if isinstance(value, bytes):
        return "0x" + value.hex() if len(value) <= 16 else f"<{numfmt.format_bytes(len(value))}>"
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, default=str, ensure_ascii=False, separators=(", ", ": "))
    return str(value)


def default_alignment(dtype: DataType) -> Alignment:
    """Numbers and durations align right, booleans centre, everything else left."""
    if dtype.is_numeric or dtype is DataType.DURATION:
        return Alignment.RIGHT
    if dtype is DataType.BOOL:
        return Alignment.CENTER
    return Alignment.LEFT


def _bool_formatter(labels: str) -> Formatter:
    true_text, sep, false_text = labels.partition("/")
    if not sep:
        raise ConfigError(f"bool format needs 'true/false' labels, got {labels!r}")
    return lambda value: true_text if value else false_text


def _as_int(arg: str, kind: str) -> int:
    try:
        number = int(arg)
    except ValueError:
        raise ConfigError(f"{kind} format expects an integer argument, got {arg!r}") from None
    if number < 0:
        raise ConfigError(f"{kind} format argument must not be negative, got {number}")
    return number


def _numeric(fn: Callable[[Any], str]) -> Formatter:
    """Wrap a numeric formatter so that non-numeric values fall back to ``format_value``."""

    def formatter(value: Any) -> str:
        if isinstance(value, (int, float, decimal.Decimal)) and not isinstance(value, bool):
            return fn(value)
        return format_value(value)

    return formatter


def parse_format(spec: str) -> Formatter:
    """Compile a format spec string into a formatter function."""
    spec = spec.strip()
    if not spec:
        raise ConfigError("empty format spec")
    if "{" in spec:
        template = spec

        def templated(value: Any) -> str:
            try:
                return template.format(value)
            except (ValueError, IndexError, KeyError) as exc:
                raise ConfigError(f"format template {template!r} failed for {value!r}: {exc}") from exc

        return templated
    kind, _, rest = spec.partition(":")
    kind = kind.strip().lower()
    args = rest.split(":") if rest else []
    first = args[0] if args else None
    if kind in ("number", "num", "float", "fixed"):
        decimals = _as_int(first, kind) if first else None
        style = args[1] if len(args) > 1 else None
        return _numeric(lambda v: numfmt.format_number(v, decimals, style=style))
    if kind in ("int", "integer"):
        return _numeric(numfmt.format_integer)
    if kind == "plain":
        decimals = _as_int(first, kind) if first else None
        return _numeric(lambda v: numfmt.format_number(v, decimals, grouping=False))
    if kind == "compact":
        places = _as_int(first, kind) if first else 1
        return _numeric(lambda v: numfmt.format_compact(v, places))
    if kind in ("percent", "pct"):
        percent_places = _as_int(first, kind) if first else 1
        return _numeric(lambda v: numfmt.format_percent(v, percent_places))
    if kind in ("currency", "money"):
        code = first or "USD"
        decimals = _as_int(args[1], kind) if len(args) > 1 else None
        numfmt.format_currency(0, code, decimals)  # validate the code eagerly
        return _numeric(lambda v: numfmt.format_currency(v, code, decimals))
    if kind == "bytes":
        binary = (first or "binary").lower() != "si"
        return _numeric(lambda v: numfmt.format_bytes(v, binary=binary))
    if kind in ("significant", "sig"):
        digits = _as_int(first, kind) if first else 3
        return _numeric(lambda v: numfmt.format_significant(v, digits))
    if kind == "delta":
        decimals = _as_int(first, kind) if first else None
        return _numeric(lambda v: numfmt.format_delta(v, decimals))
    if kind == "date":
        pattern = rest or timefmt.DATE_PATTERN
        return lambda v: timefmt.format_date(v, pattern)
    if kind == "datetime":
        custom = rest or None
        return lambda v: timefmt.format_datetime(v, custom)
    if kind == "time":
        pattern = rest or timefmt.TIME_PATTERN
        return lambda v: timefmt.format_time(v, pattern)
    if kind == "duration":
        style = first or "compact"
        if style not in timefmt.DURATION_STYLES:
            raise ConfigError(f"unknown duration style {style!r}", details={"available": list(timefmt.DURATION_STYLES)})
        return lambda v: timefmt.format_duration(v, style)
    if kind == "bool":
        return _bool_formatter(rest or "true/false")
    if kind in ("text", "str", "string"):
        limit = _as_int(first, kind) if first else None
        return (lambda v: truncate(format_value(v), limit)) if limit else format_value
    if kind == "json":
        return lambda v: json.dumps(v, default=str, ensure_ascii=False, sort_keys=True)
    raise ConfigError(f"unknown format kind {kind!r}", details={"spec": spec})
