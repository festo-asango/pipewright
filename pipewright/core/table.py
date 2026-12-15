"""In-memory tabular data.

A :class:`Table` is an immutable, row-oriented collection of dictionaries
sharing a :class:`~pipewright.core.schema.Schema`.  Every row contains exactly
the schema's columns, in schema order.  Methods never mutate the receiver;
they return new tables that may share row dictionaries, so callers must treat
rows as read-only.
"""

from __future__ import annotations

import itertools
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from .errors import ColumnNotFoundError, SchemaError
from .schema import Field, Schema
from .types import DataType, SortKey, infer_type, is_null

Row = dict[str, Any]
RowPredicate = Callable[[Mapping[str, Any]], bool]


class Table:
    """Immutable row-oriented table."""

    __slots__ = ("_schema", "_rows")

    def __init__(self, schema: Schema, rows: Iterable[Mapping[str, Any]] = (), *, validate: bool = True) -> None:
        self._schema = schema
        names = schema.names
        if validate:
            materialised: list[Row] = []
            for row in rows:
                materialised.append({name: row.get(name) for name in names})
            self._rows = materialised
        else:
            self._rows = rows if isinstance(rows, list) else list(rows)  # type: ignore[assignment]

    # -- construction -------------------------------------------------------

    @classmethod
    def from_rows(
        cls,
        rows: Iterable[Mapping[str, Any]],
        schema: Schema | None = None,
        *,
        coerce: bool = False,
        parse_strings: bool = False,
    ) -> "Table":
        """Build a table from dictionaries, inferring the schema if needed."""
        rows = list(rows)
        if schema is None:
            schema = Schema.infer(rows, parse_strings=parse_strings, sample=None)
        if coerce:
            return cls(schema, [schema.coerce_row(r) for r in rows], validate=False)
        return cls(schema, rows)

    @classmethod
    def from_records(cls, columns: Sequence[str], records: Iterable[Sequence[Any]], schema: Schema | None = None) -> "Table":
        """Build a table from positional tuples."""
        rows = [dict(zip(columns, record)) for record in records]
        if schema is None:
            schema = Schema(Field(name, _infer_or_any(row.get(name) for row in rows)) for name in columns)
        return cls(schema, rows)

    @classmethod
    def from_columns(cls, columns: Mapping[str, Sequence[Any]], schema: Schema | None = None) -> "Table":
        lengths = {name: len(values) for name, values in columns.items()}
        if len(set(lengths.values())) > 1:
            raise SchemaError("columns have different lengths", details={"lengths": lengths})
        if schema is None:
            schema = Schema(Field(name, _infer_or_any(values)) for name, values in columns.items())
        count = next(iter(lengths.values()), 0)
        names = list(columns)
        rows = [{name: columns[name][i] for name in names} for i in range(count)]
        return cls(schema, rows)

    @classmethod
    def empty(cls, schema: Schema | None = None) -> "Table":
        return cls(schema or Schema(), [], validate=False)

    # -- basic properties ---------------------------------------------------
