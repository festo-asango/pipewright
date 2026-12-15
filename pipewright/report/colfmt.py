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


def infer_formatter(dtype: DataType, values: Iterable[Any] | None = None) -> Formatter:
    """Default formatter for a column type.

    For float columns with sample ``values``, a common number of decimals
    (at most :data:`MAX_INFERRED_DECIMALS`) is chosen so that values line
    up on the decimal point.
    """
    if dtype is DataType.FLOAT and values is not None:
        decimals = common_decimals(values)
        return _numeric(lambda v: numfmt.format_number(v, decimals))
    if dtype is DataType.DURATION:
        return lambda v: timefmt.format_duration(v)
    if dtype is DataType.DATETIME:
        return lambda v: timefmt.format_datetime(v)
    return format_value


def common_decimals(values: Iterable[Any], limit: int = MAX_INFERRED_DECIMALS) -> int:
    """Smallest number of decimals (capped at ``limit``) that shows every float exactly."""
    best = 0
    for value in values:
        if not isinstance(value, float) or not math.isfinite(value):
            continue
        text = repr(value)
        if "e" in text or "E" in text:
            return limit
        fraction = text.partition(".")[2].rstrip("0")
        best = max(best, len(fraction))
        if best >= limit:
            return limit
    return best


@dataclasses.dataclass(frozen=True)
class ColumnFormat:
    """Display settings for one column.

    ``formatter`` converts non-null values to text (``None`` means "infer
    from the column type"), ``align`` overrides the type-based alignment,
    ``null`` is shown for missing values, ``header`` replaces the column
    name in table headers and ``max_width`` caps the column in text output.
    """

    formatter: Formatter | None = None
    align: Alignment | None = None
    null: str = ""
    header: str | None = None
    max_width: int | None = None

    def __post_init__(self) -> None:
        if self.align is not None and not isinstance(self.align, Alignment):
            object.__setattr__(self, "align", Alignment.parse(self.align))
        if self.max_width is not None and self.max_width < 1:
            raise ConfigError("max_width must be at least 1", details={"max_width": self.max_width})

    def format(self, value: Any) -> str:
        """Render one value, using ``null`` for missing values."""
        if is_null(value):
            return self.null
        return (self.formatter or format_value)(value)

    def merged(self, other: "ColumnFormat") -> "ColumnFormat":
        """Settings of ``other`` win where they are set."""
        return ColumnFormat(
            formatter=other.formatter or self.formatter,
            align=other.align or self.align,
            null=other.null or self.null,
            header=other.header if other.header is not None else self.header,
            max_width=other.max_width if other.max_width is not None else self.max_width,
        )

    @classmethod
    def coerce(cls, spec: Any) -> "ColumnFormat":
        """Build a format from a spec string, callable, mapping or existing format."""
        if spec is None:
            return cls()
        if isinstance(spec, ColumnFormat):
            return spec
        if isinstance(spec, str):
            return cls(formatter=parse_format(spec))
        if callable(spec):
            return cls(formatter=spec)
        if isinstance(spec, Mapping):
            options = dict(spec)
            fmt = options.pop("format", None)
            known = {"align", "null", "header", "max_width"}
            unknown = sorted(set(options) - known)
            if unknown:
                raise ConfigError(f"unknown column format option(s): {', '.join(unknown)}", details={"allowed": sorted(known | {"format"})})
            formatter = parse_format(fmt) if isinstance(fmt, str) else fmt
            return cls(formatter=formatter, **options)
        raise ConfigError(f"cannot use {type(spec).__name__} as a column format")


def _from_metadata(field: Field) -> ColumnFormat:
    meta = field.metadata or {}
    spec = meta.get("format")
    header = None
    unit = meta.get("unit")
    if unit:
        header = f"{field.name} ({unit})"
    return ColumnFormat(
        formatter=parse_format(spec) if isinstance(spec, str) else None,
        align=Alignment.parse(meta["align"]) if meta.get("align") else None,
        header=header,
    )


def resolve_formats(
    schema: Schema,
    overrides: Mapping[str, Any] | None = None,
    rows: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, ColumnFormat]:
    """Fully resolved :class:`ColumnFormat` (formatter and alignment set) per column.

    ``rows`` (a sample of the data) lets float columns pick a shared
    number of decimals.  Overrides for unknown columns raise
    :class:`~pipewright.core.errors.ColumnNotFoundError`.
    """
    overrides = dict(overrides or {})
    for name in overrides:
        if name not in schema:
            raise ColumnNotFoundError(name, schema.names)
    resolved: dict[str, ColumnFormat] = {}
    for field in schema:
        dtype = field.dtype
        if dtype in (DataType.ANY, DataType.NULL) and rows:
            dtype = _sniff_type(row.get(field.name) for row in rows)
        sample = [row.get(field.name) for row in rows] if rows is not None else None
        base = ColumnFormat(formatter=infer_formatter(dtype, sample), align=default_alignment(dtype))
        fmt = base.merged(_from_metadata(field)).merged(ColumnFormat.coerce(overrides.get(field.name)))
        resolved[field.name] = fmt
    return resolved


def _sniff_type(values: Iterable[Any]) -> DataType:
    """Type of the first non-null value, for columns declared ``any``."""
    for value in values:
        if not is_null(value):
            return type_of(value)
    return DataType.ANY


def format_rows(
    rows: Iterable[Mapping[str, Any]], columns: Sequence[str], formats: Mapping[str, ColumnFormat]
) -> list[list[str]]:
    """Format every cell of ``rows`` for the given columns."""
    plain = ColumnFormat()
    return [[formats.get(name, plain).format(row.get(name)) for name in columns] for row in rows]


def header_labels(columns: Sequence[str], formats: Mapping[str, ColumnFormat]) -> list[str]:
    """Header text per column, honouring ``ColumnFormat.header``."""
    labels = []
    for name in columns:
        fmt = formats.get(name)
        labels.append(fmt.header if fmt is not None and fmt.header is not None else name)
    return labels
