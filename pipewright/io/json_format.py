"""JSON documents: an array of objects, or objects nested inside a document.

The source locates the records with ``records_path`` (``data.items``,
``results.*.rows``), optionally flattens nested objects into dotted column
names and either applies an explicit schema or infers one.  The sink writes
an array of objects (pretty or compact), can nest dotted columns back into
objects and can wrap the array inside an envelope at ``records_path``.
"""

from __future__ import annotations

import decimal
import io
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, TextIO

from ..core.errors import ConnectorError
from ..core.registry import SINKS, SOURCES
from ..core.schema import Schema
from ..core.table import Table
from .base import FileSink, FileSource, check_choice
from .flatten import flatten_record, get_dotted, set_dotted, unflatten_record
from .values import check_decimal_as, coerce_rows, to_json_row


def extract_records(
    document: Any,
    *,
    records_path: str | None = None,
    orient: str = "records",
    flatten: bool = False,
    sep: str = ".",
    max_depth: int | None = None,
    lists: str = "keep",
    value_column: str = "value",
) -> list[dict[str, Any]]:
    """Turn a parsed JSON document into row dictionaries.

    * a list yields one row per element (non-object elements are wrapped as
      ``{value_column: element}``);
    * an object yields a single row, unless ``orient="columns"`` where it
      maps column names to equally long value lists.
    """
    node = get_dotted(document, records_path, sep=sep) if records_path else document
    if orient == "columns":
        if not isinstance(node, Mapping):
            raise ConnectorError("orient='columns' expects an object mapping column names to lists")
        lengths = {key: len(values) for key, values in node.items() if isinstance(values, list)}
        if len(lengths) != len(node) or len(set(lengths.values())) > 1:
            raise ConnectorError("orient='columns' requires every value to be a list of the same length", details={"lengths": lengths})
        count = next(iter(lengths.values()), 0)
        rows = [{key: node[key][i] for key in node} for i in range(count)]
    elif isinstance(node, list):
        rows = [dict(item) if isinstance(item, Mapping) else {value_column: item} for item in node]
    elif isinstance(node, Mapping):
        rows = [dict(node)]
    elif node is None:
        rows = []
    else:
        rows = [{value_column: node}]
    if flatten:
        rows = [flatten_record(row, sep=sep, max_depth=max_depth, lists=lists) for row in rows]
    return rows


def rows_to_table(rows: list[dict[str, Any]], schema: Schema | None, *, label: str, parse_strings: bool = False, on_type_error: str = "raise") -> Table:
    """Build a table from JSON rows, coercing to ``schema`` or inferring one."""
    if schema is not None:
        return Table(schema, list(coerce_rows(rows, schema, source=label, on_error=on_type_error)), validate=False)
    inferred = Schema.infer(rows, parse_strings=parse_strings, sample=None)
    if parse_strings:
        return Table(inferred, list(coerce_rows(rows, inferred, source=label, on_error=on_type_error)), validate=False)
    return Table(inferred, rows)


@SOURCES.register()
class JsonSource(FileSource):
    """Read JSON documents.

    ``records_path`` is a dotted path to the list of records (``*`` maps over
    lists).  ``orient`` is ``records`` or ``columns``.  ``flatten`` expands
    nested objects into ``parent.child`` columns (``sep``, ``max_depth`` and
    ``lists`` = ``keep``/``json``/``index`` refine it).  ``parse_strings``
    infers dates and numbers stored as strings; ``use_decimal`` parses
    non-integer numbers as :class:`~decimal.Decimal` to keep precision.
    """

    name = "json"

    def __init__(
        self,
        path: Any,
        *,
        records_path: str | None = None,
        orient: str = "records",
        flatten: bool = False,
        sep: str = ".",
        max_depth: int | None = None,
        lists: str = "keep",
        value_column: str = "value",
        parse_strings: bool = False,
        use_decimal: bool = False,
        on_type_error: str = "raise",
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.records_path = records_path
        self.orient = check_choice("orient", orient, ("records", "columns"))
        self.flatten = bool(flatten)
        self.sep = sep
        self.max_depth = max_depth
        self.lists = check_choice("lists", lists, ("keep", "json", "index"))
        self.value_column = value_column
        self.parse_strings = bool(parse_strings)
        self.use_decimal = bool(use_decimal)
        self.on_type_error = check_choice("on_type_error", on_type_error, ("raise", "null"))

    def parse_document(self, document: Any, label: str = "<document>", schema: Schema | None = None) -> Table:
        """Convert an already parsed document into a table."""
        rows = extract_records(
            document,
            records_path=self.records_path,
            orient=self.orient,
            flatten=self.flatten,
            sep=self.sep,
            max_depth=self.max_depth,
            lists=self.lists,
            value_column=self.value_column,
        )
        schema = schema if schema is not None else self.schema_for(None)
        return rows_to_table(rows, schema, label=label, parse_strings=self.parse_strings, on_type_error=self.on_type_error)

    def load(self, stream: TextIO, label: str) -> Any:
        """Parse JSON text from ``stream`` with precise error locations."""
        try:
            return json.load(stream, parse_float=decimal.Decimal if self.use_decimal else float)
        except json.JSONDecodeError as exc:
            raise ConnectorError(
                f"invalid JSON in {label} at line {exc.lineno}, column {exc.colno}: {exc.msg}",
                details={"source": label, "line": exc.lineno, "column": exc.colno},
            ) from exc

    def read_text(self, text: str, label: str = "<text>") -> Table:
        """Parse JSON content held in a string."""
        return self.parse_document(self.load(io.StringIO(text), label), label)

    def read_file(self, path: Path, ctx: Any = None) -> Table:
        with self.open_text(path, newline=None) as stream:
            document = self.load(stream, str(path))
        return self.parse_document(document, str(path), self.schema_for(path, ctx))


@SINKS.register()
class JsonSink(FileSink):
    """Write a table as a JSON array of objects.

    ``pretty`` indents with ``indent`` spaces; otherwise the output is
    compact.  ``records_path`` wraps the array in an envelope object
    (``{"data": {"items": [...]}}`` for ``data.items``) and ``envelope``
    supplies extra top-level members.  ``unflatten`` turns dotted columns
    back into nested objects.  ``orient="columns"`` writes
    ``{"col": [values...]}`` instead of records.  ``decimal_as`` writes
    decimals as numbers or strings; ``drop_nulls`` omits null members.
    Appending re-reads the existing array and rewrites the file atomically.
    """

    name = "json"
    streaming_append = False
    newline = None

    def __init__(
        self,
        path: Any,
        *,
        pretty: bool = True,
        indent: int = 2,
        sort_keys: bool = False,
        ensure_ascii: bool = False,
        records_path: str | None = None,
        envelope: Mapping[str, Any] | None = None,
        unflatten: bool = False,
        sep: str = ".",
        orient: str = "records",
        decimal_as: str = "number",
        drop_nulls: bool = False,
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.pretty = bool(pretty)
        self.indent = int(indent)
        self.sort_keys = bool(sort_keys)
        self.ensure_ascii = bool(ensure_ascii)
        self.records_path = records_path
        self.envelope = dict(envelope or {})
        self.unflatten = bool(unflatten)
        self.sep = sep
        self.orient = check_choice("orient", orient, ("records", "columns"))
        self.decimal_as = check_decimal_as(decimal_as)
        self.drop_nulls = bool(drop_nulls)

    def document(self, table: Table) -> Any:
        """The JSON-ready document for ``table``."""
        rows: Iterable[dict[str, Any]] = (
            to_json_row(row, decimal_as=self.decimal_as, drop_nulls=self.drop_nulls) for row in table.rows
        )
        if self.orient == "columns":
            converted = list(rows)
            payload: Any = {name: [row.get(name) for row in converted] for name in table.columns}
        else:
            payload = [unflatten_record(row, sep=self.sep) for row in rows] if self.unflatten else list(rows)
        if self.records_path:
            return set_dotted(dict(self.envelope), self.records_path, payload, sep=self.sep)
        if self.envelope:
            raise ConnectorError("'envelope' requires 'records_path' to say where the records go")
        return payload

    def write_stream(self, stream: TextIO, table: Table, *, appending: bool) -> None:
        options: dict[str, Any] = {"ensure_ascii": self.ensure_ascii, "sort_keys": self.sort_keys}
        if self.pretty:
            options["indent"] = self.indent
        else:
            options["separators"] = (",", ":")
        json.dump(self.document(table), stream, **options)
        stream.write("\n")

    def read_existing(self, target: Path) -> Table:
        source = JsonSource(
            target,
            records_path=self.records_path,
            orient=self.orient,
            flatten=self.unflatten,
            sep=self.sep,
            encoding=self.encoding,
            compression=self.compression,
        )
        return source.read()
