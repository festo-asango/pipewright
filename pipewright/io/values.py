"""Value conversion between typed rows and text or JSON representations.

Text formats (CSV, fixed width, Markdown, HTML, XML) read every cell as a
string.  :class:`NullValues` decides which strings mean "missing",
:func:`infer_text_schema` guesses column types, and :func:`coerce_rows`
converts the strings while reporting the offending row and column.  On the
way out :class:`TextFormat` renders typed values back into strings and
:func:`to_json_value` makes them JSON serialisable.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as _dt
import decimal
import math
import re
from typing import Any, Iterable, Iterator, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError, TypeCoercionError
from ..core.schema import Field, Schema
from ..core.types import DataType, infer_type

_LEADING_ZERO_RE = re.compile(r"^[+-]?0\d")
_NUMERIC_TYPES = frozenset({DataType.INT, DataType.FLOAT, DataType.DECIMAL})


class NullValues:
    """Set of strings that represent a missing value.

    Matching optionally ignores surrounding whitespace and letter case.
    """

    __slots__ = ("_values", "_case_sensitive", "_strip")

    def __init__(self, values: Iterable[str] | str | None = ("",), *, case_sensitive: bool = True, strip: bool = True) -> None:
        if values is None:
            values = ()
        elif isinstance(values, str):
            values = (values,)
        self._case_sensitive = case_sensitive
        self._strip = strip
        self._values = frozenset(self._normalise(str(v)) for v in values)

    def _normalise(self, text: str) -> str:
        if self._strip:
            text = text.strip()
        return text if self._case_sensitive else text.lower()

    def __contains__(self, text: object) -> bool:
        return isinstance(text, str) and self._normalise(text) in self._values

    def __bool__(self) -> bool:
        return bool(self._values)

    def __repr__(self) -> str:
        return f"NullValues({sorted(self._values)!r})"

    def convert(self, value: Any) -> Any:
        """``None`` if ``value`` is a null marker, else ``value`` unchanged."""
        return None if isinstance(value, str) and self._normalise(value) in self._values else value

    def apply(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """Copy of ``row`` with null markers replaced by ``None``."""
        if not self._values:
            return dict(row)
        return {key: self.convert(value) for key, value in row.items()}


def infer_text_column(values: Sequence[Any], *, preserve_leading_zeros: bool = True) -> DataType:
    """Infer a column type from string cells (``None`` marks missing values).

    Numbers written with leading zeros (``007``, ``01234``) are identifiers
    such as postal codes in practice, so they keep the ``string`` type unless
    ``preserve_leading_zeros`` is false.
    """
    dtype = infer_type(values, parse_strings=True)
    if dtype is DataType.NULL:
        return DataType.STRING
    if preserve_leading_zeros and dtype in _NUMERIC_TYPES:
        for value in values:
            if isinstance(value, str) and _LEADING_ZERO_RE.match(value.strip()):
                return DataType.STRING
    return dtype


def infer_text_schema(
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[str],
    *,
    sample: int | None = None,
    overrides: Mapping[str, DataType | str] | None = None,
    preserve_leading_zeros: bool = True,
) -> Schema:
    """Infer a schema for string rows with known column order.

    ``overrides`` pins the type of selected columns; columns that are null in
    every sampled row become strings.
    """
    overrides = dict(overrides or {})
    unknown = [name for name in overrides if name not in columns]
    if unknown:
        raise ConfigError(f"type overrides name unknown columns: {', '.join(unknown)}", details={"columns": unknown})
    sampled = rows if sample is None else rows[:sample]
    fields = []
    for name in columns:
        if name in overrides:
            fields.append(Field(name, DataType.parse(overrides[name])))
            continue
        values = [row.get(name) for row in sampled]
        fields.append(Field(name, infer_text_column(values, preserve_leading_zeros=preserve_leading_zeros)))
    return Schema(fields)


def string_schema(columns: Sequence[str]) -> Schema:
    """Schema typing every column as a string (inference disabled)."""
    return Schema(Field(name, DataType.STRING) for name in columns)


def coerce_rows(
    rows: Iterable[Mapping[str, Any]],
    schema: Schema,
    *,
    source: str = "",
    first_row: int = 1,
    on_error: str = "raise",
    line_numbers: Sequence[int] | None = None,
) -> Iterator[dict[str, Any]]:
    """Coerce rows to ``schema`` lazily.

    ``on_error`` is ``"raise"`` (wrap the failure in :class:`ConnectorError`
    naming the source, row and column) or ``"null"`` (replace unconvertible
    values with ``None``).  ``line_numbers`` gives the physical line of each
    row for error messages; otherwise rows are counted from ``first_row``.
    """
    if on_error not in ("raise", "null"):
        raise ConfigError(f"invalid on_type_error {on_error!r}; expected 'raise' or 'null'")
    fields = list(schema)
    for index, row in enumerate(rows):
        result: dict[str, Any] = {}
        for field in fields:
            value = row.get(field.name)
            try:
                result[field.name] = field.coerce(value)
            except TypeCoercionError as exc:
                if on_error == "null" and field.nullable:
                    result[field.name] = None
                    continue
                unit = "line" if line_numbers is not None else "row"
                line = line_numbers[index] if line_numbers is not None else first_row + index
                where = f" in {source}" if source else ""
                raise ConnectorError(
                    f"{unit} {line}{where}, column {field.name!r}: {exc.message}",
                    details={"source": source, unit: line, "column": field.name, "value": value},
                ) from exc
        yield result


@dataclasses.dataclass(frozen=True)
class TextFormat:
    """How typed values are rendered as text.

    ``float_format`` is a :func:`format` spec such as ``".2f"``; the date and
    time formats are :meth:`~datetime.date.strftime` patterns (ISO 8601 when
    unset).  ``decimal_separator`` replaces the ``.`` in rendered numbers,
    which European CSV files need.
    """

    null: str = ""
    true: str = "true"
    false: str = "false"
    float_format: str | None = None
    date_format: str | None = None
    datetime_format: str | None = None
    time_format: str | None = None
    decimal_separator: str = "."

    def __post_init__(self) -> None:
        if self.float_format is not None:
            try:
                format(1.5, self.float_format)
            except ValueError as exc:
                raise ConfigError(f"invalid float_format {self.float_format!r}: {exc}") from None

    def format(self, value: Any) -> str:
        """Render one value."""
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return self.null
        if isinstance(value, bool):
            return self.true if value else self.false
        if isinstance(value, float):
            text = format(value, self.float_format) if self.float_format else repr(value)
            return self._separator(text)
        if isinstance(value, decimal.Decimal):
            return self._separator(str(value))
        if isinstance(value, int):
            return str(value)
        if isinstance(value, _dt.datetime):
            return value.strftime(self.datetime_format) if self.datetime_format else value.isoformat()
        if isinstance(value, _dt.date):
            return value.strftime(self.date_format) if self.date_format else value.isoformat()
        if isinstance(value, _dt.time):
            return value.strftime(self.time_format) if self.time_format else value.isoformat()
        if isinstance(value, str):
            return value
        return DataType.STRING.coerce(value)

    def _separator(self, text: str) -> str:
        return text if self.decimal_separator == "." else text.replace(".", self.decimal_separator)

    def format_row(self, row: Mapping[str, Any], columns: Sequence[str]) -> list[str]:
        """Render the given columns of ``row`` in order."""
        return [self.format(row.get(name)) for name in columns]


def to_json_value(value: Any, *, decimal_as: str = "number") -> Any:
    """Convert a typed value into something :func:`json.dumps` accepts.

    Dates and times become ISO strings, durations seconds, bytes base64
    text, decimals numbers (or strings with ``decimal_as="string"`` to keep
    precision) and non-finite floats ``None``.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, decimal.Decimal):
        if decimal_as == "string":
            return str(value)
        if not value.is_finite():
            return None
        return int(value) if value == value.to_integral_value() and value.as_tuple().exponent >= 0 else float(value)
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Mapping):
        return {str(k): to_json_value(v, decimal_as=decimal_as) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=repr) if isinstance(value, (set, frozenset)) else value
        return [to_json_value(v, decimal_as=decimal_as) for v in items]
    return str(value)


def to_json_row(row: Mapping[str, Any], *, decimal_as: str = "number", drop_nulls: bool = False) -> dict[str, Any]:
    """JSON-ready copy of ``row``; ``drop_nulls`` omits keys whose value is null."""
    return {
        key: to_json_value(value, decimal_as=decimal_as)
        for key, value in row.items()
        if not (drop_nulls and value is None)
    }


def check_decimal_as(value: str) -> str:
    """Validate the ``decimal_as`` option of JSON sinks."""
    if value not in ("number", "string"):
        raise ConfigError(f"invalid decimal_as {value!r}; expected 'number' or 'string'")
    return value


def unique_names(names: Iterable[str | None], *, prefix: str = "column_") -> list[str]:
    """Clean header names: strip, fill blanks with ``column_N`` and de-duplicate.

    Duplicates get ``_2``, ``_3`` ... suffixes, skipping names already taken.
    """
    cleaned = [(name or "").strip() for name in names]
    result: list[str] = []
    taken: set[str] = set()
    explicit = {name for name in cleaned if name}
    for position, name in enumerate(cleaned, start=1):
        base = name or f"{prefix}{position}"
        candidate = base
        counter = 2
        while candidate in taken or (not name and candidate in explicit):
            candidate = f"{base}_{counter}"
            counter += 1
        taken.add(candidate)
        result.append(candidate)
    return result
