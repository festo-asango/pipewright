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


def _chunks(items: Iterator[RowPair], size: int) -> Iterator[list[RowPair]]:
    while True:
        chunk = list(itertools.islice(items, size))
        if not chunk:
            return
        yield chunk


@SOURCES.register(aliases=("delimited",))
class CsvSource(FileSource):
    """Read delimited text files.

    Dialect options (``delimiter``, ``quotechar``, ``escapechar``,
    ``doublequote``, ``quoting``, ``skipinitialspace``) default to sniffing
    the delimiter from the first ``sniff_bytes`` characters.

    ``header``
        ``True`` (first row holds names), ``False`` or ``"auto"`` (sniff).
    ``columns``
        Column names; replaces the header names or names headerless data.
    ``usecols``
        Subset of columns to keep, by name or zero-based position.
    ``schema`` / ``types`` / ``infer_types`` / ``infer_sample``
        An explicit schema wins; otherwise types are inferred from the first
        ``infer_sample`` rows (``None`` = every row when reading fully) with
        ``types`` pinning individual columns.  Without inference every column
        is a string.
    ``null_values``
        Strings read as null (default: the empty string).
    ``skip_rows`` / ``comment`` / ``skip_blank_lines``
        Physical lines skipped before the header, full-line comment prefix,
        and whether empty lines are ignored.
    ``short_rows`` / ``long_rows``
        ``pad`` short rows with nulls or raise (``error``); ``truncate`` or
        reject (``error``) extra fields.  Trailing empty fields are always
        tolerated.
    ``trim``
        Strip surrounding whitespace from every value.
    ``on_type_error``
        ``raise`` or ``null`` when a value does not fit its column type.
    """

    name = "csv"
    #: Delimiter used when the option is not given; ``None`` sniffs it.
    default_delimiter: ClassVar[str | None] = None

    def __init__(
        self,
        path: Any,
        *,
        delimiter: str | None = None,
        quotechar: str | None = '"',
        escapechar: str | None = None,
        doublequote: bool = True,
        quoting: str | int = "minimal",
        skipinitialspace: bool = False,
        header: bool | str = True,
        columns: Sequence[str] | None = None,
        usecols: Sequence[str | int] | None = None,
        types: Mapping[str, str] | None = None,
        infer_types: bool = True,
        infer_sample: int | None = 1000,
        null_values: Sequence[str] | str | None = ("",),
        skip_rows: int = 0,
        comment: str | None = None,
        skip_blank_lines: bool = True,
        short_rows: str = "pad",
        long_rows: str = "error",
        trim: bool = False,
        on_type_error: str = "raise",
        preserve_leading_zeros: bool = True,
        sniff_bytes: int = 65536,
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        delimiter = delimiter if delimiter is not None else self.default_delimiter
        self.sniff = delimiter is None
        self.dialect = DialectOptions.create(
            delimiter=delimiter or ",",
            quotechar=quotechar,
            escapechar=escapechar,
            doublequote=doublequote,
            quoting=quoting,
            skipinitialspace=skipinitialspace,
        )
        if isinstance(header, str):
            if header.lower() != "auto":
                raise ConfigError(f"header must be true, false or 'auto', got {header!r}")
            header = "auto"
        self.header = header
        self.columns = list(columns) if columns is not None else None
        if self.columns is not None and len(set(self.columns)) != len(self.columns):
            raise ConfigError("columns contains duplicate names", details={"columns": self.columns})
        self.usecols = list(usecols) if usecols is not None else None
        self.types = {name: DataType.parse(t) for name, t in (types or {}).items()}
        self.infer_types = bool(infer_types)
        self.infer_sample = check_non_negative("infer_sample", infer_sample)
        self.null_values = NullValues(null_values)
        self.skip_rows = check_non_negative("skip_rows", skip_rows, allow_none=False) or 0
        if comment is not None and not comment:
            raise ConfigError("comment must be a non-empty prefix or None")
        self.comment = comment
        self.skip_blank_lines = bool(skip_blank_lines)
        self.short_rows = check_choice("short_rows", short_rows, ("pad", "error"))
        self.long_rows = check_choice("long_rows", long_rows, ("error", "truncate"))
        self.trim = bool(trim)
        self.on_type_error = check_choice("on_type_error", on_type_error, ("raise", "null"))
        self.preserve_leading_zeros = bool(preserve_leading_zeros)
        if not isinstance(sniff_bytes, int) or sniff_bytes < 256:
            raise ConfigError("sniff_bytes must be an integer of at least 256")
        self.sniff_bytes = sniff_bytes

    # -- scanning ------------------------------------------------------------

    def _prepare(self, stream: TextIO) -> tuple[_Lines, DialectOptions, bool]:
        """Skip leading rows, sniff dialect/header and return the line iterator."""
        raw = iter(stream)
        for _ in range(self.skip_rows):
            if next(raw, None) is None:
                break
        buffered: list[str] = []
        dialect = self.dialect
        header = self.header
        if self.sniff or header == "auto":
            size = 0
            for line in raw:
                buffered.append(line)
                size += len(line)
                if size >= self.sniff_bytes:
                    break
            sample = "".join(
                line for line in buffered if not (self.comment and line.lstrip().startswith(self.comment))
            )
            if self.sniff:
                dialect = sniff_dialect(sample, self.dialect)
            if header == "auto":
                header = sniff_header(sample, dialect)
        lines = _Lines(itertools.chain(buffered, raw), comment=self.comment, start=self.skip_rows)
        return lines, dialect, bool(header)

    def _names(self, header_row: list[str] | None, width: int, explicit: Schema | None, label: str) -> list[str]:
        if header_row is not None:
            names = unique_names(header_row)
            if self.columns is not None:
                if len(self.columns) != len(names):
                    raise ConnectorError(
                        f"{label}: 'columns' lists {len(self.columns)} names but the header has {len(names)}",
                        details={"source": label, "header": names},
                    )
                return list(self.columns)
            return names
        if self.columns is not None:
            return list(self.columns)
        if explicit is not None:
            return explicit.names
        return [f"column_{i}" for i in range(1, width + 1)]

    def _projection(self, names: list[str], label: str) -> list[tuple[int, str]]:
        if self.usecols is None:
            return list(enumerate(names))
        selected: list[tuple[int, str]] = []
        for item in self.usecols:
            if isinstance(item, int) and not isinstance(item, bool):
                if not 0 <= item < len(names):
                    raise ConnectorError(f"{label}: usecols position {item} is out of range (0-{len(names) - 1})")
                selected.append((item, names[item]))
            elif item in names:
                selected.append((names.index(item), item))
            else:
                raise ConnectorError(f"{label}: usecols names unknown column {item!r}", details={"columns": names})
        return selected

    def scan(self, stream: TextIO, label: str, explicit: Schema | None = None) -> tuple[list[str], Iterator[RowPair]]:
        """Parse ``stream`` into column names and lazy ``(line, row)`` pairs."""
        lines, dialect, has_header = self._prepare(stream)
        reader = csv.reader(lines, **dialect.reader_kwargs())

        def next_row() -> list[str] | None:
            try:
                for fields in reader:
                    if fields or not self.skip_blank_lines:
                        return fields
            except csv.Error as exc:
                raise ConnectorError(f"{label}, line {lines.line_no}: malformed CSV: {exc}", details={"source": label, "line": lines.line_no}) from exc
            return None

        first = next_row()
        if first is None:
            names = self._names(None, 0, explicit, label) if (self.columns or explicit) else []
            return [name for _, name in self._projection(names, label)] if names else [], iter(())
        header_row = first if has_header else None
        names = self._names(header_row, len(first), explicit, label)
        projection = self._projection(names, label)
        width = len(names)
        pending = None if has_header else (lines.line_no, first)

        def rows() -> Iterator[RowPair]:
            nonlocal pending
            while True:
                if pending is not None:
                    line_no, fields = pending
                    pending = None
                else:
                    fields = next_row()
                    if fields is None:
                        return
                    line_no = lines.line_no
                yield line_no, self._make_row(fields, width, projection, label, line_no)

        return [name for _, name in projection], rows()
