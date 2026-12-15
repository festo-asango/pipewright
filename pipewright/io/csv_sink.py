"""Delimited text sinks: CSV, TSV and pipe-separated files."""

from __future__ import annotations

import csv
import decimal
import io
from pathlib import Path
from typing import Any, ClassVar, TextIO

from ..core.errors import ConfigError, ConnectorError
from ..core.registry import SINKS
from ..core.table import Table
from .base import FileSink
from .compression import open_binary_reader, resolve_compression
from .csv_dialect import DialectOptions
from .encoding import open_text_reader
from .values import TextFormat

_RAW_NUMBER_QUOTING = frozenset({csv.QUOTE_NONNUMERIC})
_RAW_NULL_QUOTING = frozenset(q for q in (getattr(csv, "QUOTE_NOTNULL", None), getattr(csv, "QUOTE_STRINGS", None)) if q is not None)


@SINKS.register(aliases=("delimited",))
class CsvSink(FileSink):
    """Write a table as delimited text.

    ``header`` writes the column names first (skipped when appending to a
    non-empty file, whose header must then match the table's columns).
    ``null`` is the text written for missing values; ``true``/``false``,
    ``float_format``, ``date_format``, ``datetime_format``, ``time_format``
    and ``decimal_separator`` control value rendering.  The dialect options
    mirror :class:`~pipewright.io.csv_source.CsvSource`.
    """

    name = "csv"
    default_delimiter: ClassVar[str] = ","

    def __init__(
        self,
        path: Any,
        *,
        delimiter: str | None = None,
        quotechar: str | None = '"',
        escapechar: str | None = None,
        doublequote: bool = True,
        quoting: str | int = "minimal",
        lineterminator: str = "\n",
        header: bool = True,
        null: str = "",
        true: str = "true",
        false: str = "false",
        float_format: str | None = None,
        date_format: str | None = None,
        datetime_format: str | None = None,
        time_format: str | None = None,
        decimal_separator: str = ".",
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.dialect = DialectOptions.create(
            delimiter=delimiter or self.default_delimiter,
            quotechar=quotechar,
            escapechar=escapechar,
            doublequote=doublequote,
            quoting=quoting,
            lineterminator=lineterminator,
        )
        if decimal_separator == self.dialect.delimiter:
            raise ConfigError("decimal_separator must differ from the delimiter")
        self.header = bool(header)
        self.text_format = TextFormat(
            null=null,
            true=true,
            false=false,
            float_format=float_format,
            date_format=date_format,
            datetime_format=datetime_format,
            time_format=time_format,
            decimal_separator=decimal_separator,
        )
