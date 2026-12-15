"""JSON Lines (newline-delimited JSON) sources and sinks.

The source streams one object per line and applies a bad-line policy:
``raise`` on the first malformed line, ``skip`` it (counting it in the run
metrics), or ``collect`` it into :attr:`JsonLinesSource.errors` for later
inspection.  ``max_errors`` aborts a read that produces too many bad lines
even under the lenient policies.
"""

from __future__ import annotations

import dataclasses
import decimal
import itertools
import json
from pathlib import Path
from typing import Any, Iterable, Iterator, TextIO

from ..core.errors import ConnectorError, TypeCoercionError
from ..core.registry import SINKS, SOURCES
from ..core.schema import Schema
from ..core.table import Table
from .base import FileSink, FileSource, check_choice, check_non_negative
from .compression import NONE, resolve_compression
from .flatten import flatten_record, unflatten_record
from .values import check_decimal_as, to_json_row

_MAX_TEXT = 200


@dataclasses.dataclass(frozen=True)
class BadLine:
    """A line that could not be turned into a row."""

    source: str
    line_number: int
    text: str
    error: str

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    def __str__(self) -> str:
        return f"{self.source}:{self.line_number}: {self.error}"


class _Parser:
    """Stateful line parser shared by the file and HTTP code paths."""

    def __init__(self, owner: "JsonLinesSource", label: str, ctx: Any) -> None:
        self.owner = owner
        self.label = label
        self.ctx = ctx
        self.bad = 0
        self._decoder = json.JSONDecoder(parse_float=decimal.Decimal if owner.use_decimal else float)

    def reject(self, line_number: int, text: str, error: str) -> None:
        owner = self.owner
        if owner.on_error == "raise":
            raise ConnectorError(
                f"{self.label}, line {line_number}: {error}",
                details={"source": self.label, "line": line_number},
            )
        self.bad += 1
        bad = BadLine(self.label, line_number, text[:_MAX_TEXT], error)
        if owner.on_error == "collect":
            owner.errors.append(bad)
        metrics = getattr(self.ctx, "metrics", None)
        if metrics is not None:
            metrics.incr("bad_lines")
        logger = getattr(self.ctx, "logger", None)
        if logger is not None:
            logger.warning("skipping bad line %s", bad)
        if owner.max_errors is not None and self.bad > owner.max_errors:
            raise ConnectorError(
                f"{self.label}: more than {owner.max_errors} bad lines (last at line {line_number}: {error})",
                details={"source": self.label, "bad_lines": self.bad},
            )

    def rows(self, lines: Iterable[str], schema: Schema | None) -> Iterator[dict[str, Any]]:
        owner = self.owner
        for number, raw in enumerate(lines, start=1):
            text = raw.strip()
            if not text:
                continue
            try:
                value = self._decoder.decode(text)
            except json.JSONDecodeError as exc:
                self.reject(number, text, f"invalid JSON: {exc.msg} at column {exc.colno}")
                continue
            if not isinstance(value, dict):
                if owner.value_column is None:
                    self.reject(number, text, f"expected a JSON object, found {type(value).__name__}")
                    continue
                value = {owner.value_column: value}
            if owner.flatten:
                value = flatten_record(value, sep=owner.sep, max_depth=owner.max_depth)
            if schema is not None:
                try:
                    value = schema.coerce_row(value)
                except TypeCoercionError as exc:
                    self.reject(number, text, exc.message)
                    continue
            yield value


@SOURCES.register(aliases=("ndjson", "jsonlines", "json_lines", "ldjson"))
class JsonLinesSource(FileSource):
    """Read newline-delimited JSON.

    ``on_error`` is ``raise``, ``skip`` or ``collect`` and also covers values
    that do not fit an explicit schema.  ``value_column`` wraps non-object
    lines (``42``, ``"text"``) as ``{value_column: ...}`` instead of treating
    them as bad.  ``flatten`` expands nested objects into dotted columns.
    Without a schema, batches carry a schema that grows as new keys appear.
    """

    name = "jsonl"

    def __init__(
        self,
        path: Any,
        *,
        on_error: str = "raise",
        max_errors: int | None = None,
        value_column: str | None = None,
        flatten: bool = False,
        sep: str = ".",
        max_depth: int | None = None,
        use_decimal: bool = False,
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.on_error = check_choice("on_error", on_error, ("raise", "skip", "collect"))
        self.max_errors = check_non_negative("max_errors", max_errors)
        self.value_column = value_column
        self.flatten = bool(flatten)
        self.sep = sep
        self.max_depth = max_depth
        self.use_decimal = bool(use_decimal)
        #: Bad lines gathered by the most recent read with ``on_error="collect"``.
        self.errors: list[BadLine] = []

    def parse_lines(self, lines: Iterable[str], label: str = "<lines>", ctx: Any = None, schema: Schema | None = None) -> Table:
        """Parse an iterable of JSON Lines text into a table."""
        schema = schema if schema is not None else self.schema_for(None)
        rows = list(_Parser(self, label, ctx).rows(lines, schema))
        if schema is not None:
            return Table(schema, rows, validate=False)
        return Table.from_rows(rows)

    def read(self, ctx: Any = None) -> Table:
        self.errors = []
        return super().read(ctx)

    def iter_batches(self, batch_size: int = 10_000, ctx: Any = None) -> Iterator[Table]:
        self.errors = []
        yield from super().iter_batches(batch_size, ctx)

    def read_file(self, path: Path, ctx: Any = None) -> Table:
        with self.open_text(path, newline=None) as stream:
            lines: Iterable[str] = stream
            if self.limit is not None:
                lines = _limited_lines(stream, self.limit)
            table = self.parse_lines(lines, str(path), ctx, self.schema_for(path, ctx))
        return table.head(self.limit) if self.limit is not None else table

    def iter_file_batches(self, path: Path, batch_size: int, ctx: Any = None) -> Iterator[Table]:
        explicit = self.schema_for(path, ctx)
        schema = explicit
        emitted = False
        with self.open_text(path, newline=None) as stream:
            rows = _Parser(self, str(path), ctx).rows(stream, explicit)
            while True:
                chunk = list(itertools.islice(rows, batch_size))
                if not chunk:
                    break
                emitted = True
                if explicit is not None:
                    yield Table(explicit, chunk, validate=False)
                    continue
                batch_schema = Schema.infer(chunk, sample=None)
                schema = batch_schema if schema is None else schema.merge(batch_schema)
                if schema == batch_schema:
                    yield Table(schema, chunk)
                else:
                    # Earlier batches widened some types; keep values consistent with them.
                    yield Table(schema, [schema.coerce_row(row) for row in chunk], validate=False)
        if not emitted:
            yield Table.empty(schema)


def _limited_lines(stream: TextIO, limit: int) -> Iterator[str]:
    """Yield lines until ``limit`` non-blank lines were produced.

    Bad lines count towards the limit, so a lenient read may return fewer
    rows; the caller trims to the exact limit afterwards.
    """
    produced = 0
    for line in stream:
        if produced >= limit:
            return
        if line.strip():
            produced += 1
        yield line


@SINKS.register(aliases=("ndjson", "jsonlines", "json_lines", "ldjson"))
class JsonLinesSink(FileSink):
    """Write one compact JSON object per line.

    ``drop_nulls`` omits null members, ``unflatten`` nests dotted columns,
    ``sort_keys`` orders members, and ``decimal_as`` chooses how decimals are
    written.  Appending simply adds lines.
    """

    name = "jsonl"
    newline = None

    def __init__(
        self,
        path: Any,
        *,
        sort_keys: bool = False,
        ensure_ascii: bool = False,
        drop_nulls: bool = False,
        unflatten: bool = False,
        sep: str = ".",
        decimal_as: str = "number",
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.sort_keys = bool(sort_keys)
        self.ensure_ascii = bool(ensure_ascii)
        self.drop_nulls = bool(drop_nulls)
        self.unflatten = bool(unflatten)
        self.sep = sep
        self.decimal_as = check_decimal_as(decimal_as)

    def encode_row(self, row: dict[str, Any]) -> str:
        """Serialise one row as a JSON line (without the newline)."""
        payload = to_json_row(row, decimal_as=self.decimal_as, drop_nulls=self.drop_nulls)
        if self.unflatten:
            payload = unflatten_record(payload, sep=self.sep)
        return json.dumps(payload, ensure_ascii=self.ensure_ascii, sort_keys=self.sort_keys, separators=(",", ":"))

    def check_append(self, target: Path, table: Table) -> Table:
        """Remember whether the file lacks a final newline (uncompressed files only)."""
        self._leading_newline = False
        if resolve_compression(target, self.compression) == NONE:
            with open(target, "rb") as handle:
                handle.seek(-1, 2)
                self._leading_newline = handle.read(1) not in (b"\n", b"\r")
        return table

    def write_stream(self, stream: TextIO, table: Table, *, appending: bool) -> None:
        if appending and getattr(self, "_leading_newline", False):
            stream.write("\n")
        encode = self.encode_row
        for row in table.rows:
            stream.write(encode(row))
            stream.write("\n")
