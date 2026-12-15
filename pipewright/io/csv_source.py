"""Delimited text sources: CSV, TSV and pipe-separated files.

Parsing happens in two phases.  :meth:`CsvSource.scan` turns a text stream
into column names plus a lazy iterator of ``(line_number, row)`` pairs with
null markers already replaced by ``None``; the typing phase then either
applies an explicit schema or infers one from a sample of rows.  Because the
scan is lazy, :meth:`CsvSource.iter_batches` streams arbitrarily large files
while holding only one batch (plus the inference sample) in memory.
"""

from __future__ import annotations

import csv
import io
import itertools
from pathlib import Path
from typing import Any, ClassVar, Iterable, Iterator, Mapping, Sequence, TextIO

from ..core.errors import ConfigError, ConnectorError
from ..core.registry import SOURCES
from ..core.schema import Schema
from ..core.table import Table
from ..core.types import DataType
from .base import FileSource, check_choice, check_non_negative
from .csv_dialect import DialectOptions, sniff_dialect, sniff_header
from .values import NullValues, coerce_rows, infer_text_schema, string_schema, unique_names

RowPair = tuple[int, dict[str, Any]]


class _Lines:
    """Iterator over physical lines that tracks the number of the last line read.

    Full-line comments are dropped here, before the csv module sees them.
    """

    def __init__(self, source: Iterable[str], *, comment: str | None, start: int = 0) -> None:
        self._source = iter(source)
        self._comment = comment
        self.line_no = start

    def __iter__(self) -> "_Lines":
        return self

    def __next__(self) -> str:
        while True:
            line = next(self._source)
            self.line_no += 1
            if self._comment and line.lstrip().startswith(self._comment):
                continue
            return line
