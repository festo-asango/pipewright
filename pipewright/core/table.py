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

    @property
    def schema(self) -> Schema:
        return self._schema

    @property
    def columns(self) -> list[str]:
        return self._schema.names

    @property
    def num_rows(self) -> int:
        return len(self._rows)

    @property
    def num_columns(self) -> int:
        return len(self._schema)

    @property
    def shape(self) -> tuple[int, int]:
        return (self.num_rows, self.num_columns)

    def __len__(self) -> int:
        return len(self._rows)

    def __iter__(self) -> Iterator[Row]:
        return iter(self._rows)

    def __bool__(self) -> bool:
        return bool(self._rows)

    def __getitem__(self, key: int | slice | str) -> Any:
        if isinstance(key, str):
            return self.column(key)
        if isinstance(key, slice):
            return Table(self._schema, self._rows[key], validate=False)
        return self._rows[key]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Table):
            return NotImplemented
        return self._schema == other._schema and self._rows == other._rows

    def __repr__(self) -> str:
        return f"<Table {self.num_rows} rows x {self.num_columns} columns: {', '.join(self.columns)}>"

    @property
    def rows(self) -> list[Row]:
        """The underlying row list (do not mutate)."""
        return self._rows

    def row(self, index: int) -> Row:
        return self._rows[index]

    def column(self, name: str) -> list[Any]:
        if name not in self._schema:
            raise ColumnNotFoundError(name, self.columns)
        return [row[name] for row in self._rows]

    def to_dicts(self) -> list[Row]:
        """Deep-enough copy of the rows that callers may mutate freely."""
        return [dict(row) for row in self._rows]

    def to_records(self) -> list[tuple[Any, ...]]:
        names = self.columns
        return [tuple(row[n] for n in names) for row in self._rows]

    def to_columns(self) -> dict[str, list[Any]]:
        return {name: self.column(name) for name in self.columns}

    # -- slicing ------------------------------------------------------------

    def head(self, n: int = 5) -> "Table":
        return Table(self._schema, self._rows[: max(n, 0)], validate=False)

    def tail(self, n: int = 5) -> "Table":
        return Table(self._schema, self._rows[-n:] if n > 0 else [], validate=False)

    def slice(self, start: int, stop: int | None = None) -> "Table":
        return Table(self._schema, self._rows[start:stop], validate=False)

    def take(self, indices: Iterable[int]) -> "Table":
        return Table(self._schema, [self._rows[i] for i in indices], validate=False)

    def batches(self, size: int) -> Iterator["Table"]:
        if size <= 0:
            raise ValueError("batch size must be positive")
        for start in range(0, len(self._rows), size):
            yield self.slice(start, start + size)

    # -- column operations --------------------------------------------------

    def select(self, names: Sequence[str]) -> "Table":
        schema = self._schema.select(names)
        return Table(schema, [{n: row[n] for n in names} for row in self._rows], validate=False)

    def drop(self, names: Iterable[str]) -> "Table":
        schema = self._schema.drop(names)
        keep = schema.names
        return Table(schema, [{n: row[n] for n in keep} for row in self._rows], validate=False)

    def rename(self, mapping: Mapping[str, str]) -> "Table":
        schema = self._schema.rename(mapping)
        pairs = [(old, mapping.get(old, old)) for old in self.columns]
        return Table(schema, [{new: row[old] for old, new in pairs} for row in self._rows], validate=False)

    def with_column(
        self,
        name: str,
        values: Sequence[Any] | Callable[[Row], Any],
        dtype: DataType | str | None = None,
    ) -> "Table":
        """Add or replace a column from a sequence or a per-row function."""
        if callable(values):
            computed = [values(row) for row in self._rows]
        else:
            computed = list(values)
            if len(computed) != len(self._rows):
                raise SchemaError(
                    f"column {name!r} has {len(computed)} values for {len(self._rows)} rows",
                    details={"column": name},
                )
        resolved = DataType.parse(dtype) if dtype is not None else _infer_or_any(computed)
        existing = self._schema.get(name)
        field = existing.with_type(resolved) if existing else Field(name, resolved)
        schema = self._schema.replace(field)
        rows = []
        for row, value in zip(self._rows, computed):
            new_row = dict(row)
            new_row[name] = value
            rows.append(new_row)
        if existing is None:
            return Table(schema, rows, validate=False)
        # keep column order consistent with the schema
        names = schema.names
        return Table(schema, [{n: r[n] for n in names} for r in rows], validate=False)
