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

    def _cell(self, value: Any) -> Any:
        quoting = self.dialect.quoting
        if value is None and quoting in _RAW_NULL_QUOTING:
            # QUOTE_NOTNULL / QUOTE_STRINGS distinguish None from "" themselves.
            return None
        if (
            quoting in _RAW_NUMBER_QUOTING
            and isinstance(value, (int, float, decimal.Decimal))
            and not isinstance(value, bool)
            and self.text_format.float_format is None
            and self.text_format.decimal_separator == "."
        ):
            return value
        return self.text_format.format(value)

    def write_stream(self, stream: TextIO, table: Table, *, appending: bool) -> None:
        writer = csv.writer(stream, **self.dialect.writer_kwargs())
        columns = table.columns
        if self.header and not appending:
            writer.writerow(columns)
        cell = self._cell
        try:
            for row in table.rows:
                writer.writerow([cell(row[name]) for name in columns])
        except csv.Error as exc:
            raise ConnectorError(
                f"cannot write CSV row: {exc}; set escapechar or a different quoting style",
                details={"path": str(self.path)},
            ) from exc

    def existing_header(self, target: Path) -> list[str] | None:
        """Header row of an existing file (``None`` if the file is empty)."""
        codec = resolve_compression(target, self.compression)
        with open_binary_reader(target, codec) as binary:
            text = open_text_reader(binary, self.encoding, errors="replace", newline="")
            try:
                first = text.readline()
            finally:
                text.detach()
        if not first.strip():
            return None
        reader_kwargs = self.dialect.reader_kwargs()
        return next(csv.reader(io.StringIO(first), **reader_kwargs), None)

    def check_append(self, target: Path, table: Table) -> Table:
        """Ensure the table matches the header of the file being appended to.

        Columns are reordered to the file's order when they are the same set;
        any other difference raises :class:`ConnectorError`.
        """
        if not self.header:
            return table
        existing = self.existing_header(target)
        if existing is None or existing == table.columns:
            return table
        if sorted(existing) == sorted(table.columns):
            return table.select(existing)
        raise ConnectorError(
            f"cannot append to {target}: its columns {existing} differ from {table.columns}",
            details={"path": str(target), "file_columns": existing, "table_columns": table.columns},
        )

    def describe(self) -> dict[str, Any]:
        info = super().describe()
        info["delimiter"] = self.dialect.delimiter
        return info


@SINKS.register(aliases=("tab",))
class TsvSink(CsvSink):
    """Tab-separated values."""

    name = "tsv"
    default_delimiter = "\t"


@SINKS.register(aliases=("pipe",))
class PsvSink(CsvSink):
    """Pipe-separated values."""

    name = "psv"
    default_delimiter = "|"
