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
