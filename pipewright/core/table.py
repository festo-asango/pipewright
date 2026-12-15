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

    def cast(self, types: Mapping[str, DataType | str], *, strict: bool = False) -> "Table":
        schema = self._schema.with_types(**{k: DataType.parse(v) for k, v in types.items()})
        targets = {name: schema.field(name) for name in types}
        rows = []
        for row in self._rows:
            new_row = dict(row)
            for name, field in targets.items():
                new_row[name] = field.coerce(row[name], strict=strict)
            rows.append(new_row)
        return Table(schema, rows, validate=False)

    def with_schema(self, schema: Schema, *, coerce: bool = True, strict: bool = False) -> "Table":
        if coerce:
            return Table(schema, [schema.coerce_row(r, strict=strict) for r in self._rows], validate=False)
        return Table(schema, self._rows)

    # -- row operations -----------------------------------------------------

    def filter(self, predicate: RowPredicate) -> "Table":
        return Table(self._schema, [row for row in self._rows if predicate(row)], validate=False)

    def map_rows(self, fn: Callable[[Row], Mapping[str, Any]], schema: Schema | None = None) -> "Table":
        mapped = [dict(fn(row)) for row in self._rows]
        if schema is None:
            schema = Schema.infer(mapped, sample=None) if mapped else self._schema
        return Table(schema, mapped)

    def sort_by(self, keys: str | Sequence[str], descending: bool | Sequence[bool] = False) -> "Table":
        """Stable multi-key sort; nulls sort first ascending, last descending."""
        if isinstance(keys, str):
            keys = [keys]
        self._schema.require(keys)
        if isinstance(descending, bool):
            flags = [descending] * len(keys)
        else:
            flags = list(descending)
            if len(flags) != len(keys):
                raise ValueError("descending must match the number of sort keys")
        rows = list(self._rows)
        rows.sort(key=lambda r: tuple(SortKey(r[k], d) for k, d in zip(keys, flags)))
        return Table(self._schema, rows, validate=False)

    def distinct(self, columns: Sequence[str] | None = None) -> "Table":
        names = list(columns) if columns else self.columns
        self._schema.require(names)
        seen: set[tuple] = set()
        rows = []
        for row in self._rows:
            key = tuple(_hashable(row[n]) for n in names)
            if key not in seen:
                seen.add(key)
                rows.append(row)
        return Table(self._schema, rows, validate=False)

    def concat(self, *others: "Table", widen: bool = True) -> "Table":
        schema = self._schema
        for other in others:
            schema = schema.merge(other.schema, widen=widen)
        rows = itertools.chain(self._rows, *(o.rows for o in others))
        return Table(schema, rows)

    def group_rows(self, keys: Sequence[str]) -> dict[tuple, list[Row]]:
        """Partition rows by key columns, preserving first-seen key order."""
        self._schema.require(keys)
        groups: dict[tuple, list[Row]] = {}
        for row in self._rows:
            groups.setdefault(tuple(_hashable(row[k]) for k in keys), []).append(row)
        return groups

    def count_nulls(self) -> dict[str, int]:
        counts = {name: 0 for name in self.columns}
        for row in self._rows:
            for name in counts:
                if is_null(row[name]):
                    counts[name] += 1
        return counts

    # -- rendering ----------------------------------------------------------

    def pretty(self, max_rows: int = 20, max_width: int = 30) -> str:
        """Plain-text grid, truncated to ``max_rows`` rows."""
        names = self.columns
        shown = self._rows[:max_rows]
        cells = [[_cell(row[n], max_width) for n in names] for row in shown]
        widths = [len(n) for n in names]
        for line in cells:
            widths = [max(w, len(c)) for w, c in zip(widths, line)]
        sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
        out = [sep, "| " + " | ".join(n.ljust(w) for n, w in zip(names, widths)) + " |", sep]
        for line in cells:
            out.append("| " + " | ".join(c.ljust(w) for c, w in zip(line, widths)) + " |")
        out.append(sep)
        if len(self._rows) > max_rows:
            out.append(f"... {len(self._rows) - max_rows} more rows")
        return "\n".join(out)


def _cell(value: Any, max_width: int) -> str:
    text = "null" if value is None else str(value)
    text = text.replace("\n", "\\n")
    if len(text) > max_width:
        text = text[: max_width - 1] + "…"
    return text


def _hashable(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_hashable(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _hashable(v)) for k, v in value.items()))
    if isinstance(value, set):
        return frozenset(value)
    return value


def _infer_or_any(values: Iterable[Any]) -> DataType:
    dtype = infer_type(values)
    return DataType.ANY if dtype is DataType.NULL else dtype


def hashable(value: Any) -> Any:
    """Public alias of the hashing helper used by grouping operations."""
    return _hashable(value)
