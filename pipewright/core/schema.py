"""Column and table schemas."""

from __future__ import annotations

import dataclasses
import json
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .errors import ColumnNotFoundError, SchemaError, TypeCoercionError
from .types import DataType, can_cast, coerce, common_supertype, infer_type


@dataclasses.dataclass(frozen=True)
class Field:
    """A named, typed column.

    ``metadata`` is free-form and is preserved through transforms; validators
    and reporters use it for things like units, descriptions or PII flags.
    """

    name: str
    dtype: DataType = DataType.ANY
    nullable: bool = True
    description: str = ""
    metadata: Mapping[str, Any] = dataclasses.field(default_factory=dict, compare=False, hash=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise SchemaError("field name must be a non-empty string", details={"name": self.name})
        if not isinstance(self.dtype, DataType):
            object.__setattr__(self, "dtype", DataType.parse(self.dtype))

    def with_name(self, name: str) -> "Field":
        return dataclasses.replace(self, name=name)

    def with_type(self, dtype: DataType | str) -> "Field":
        return dataclasses.replace(self, dtype=DataType.parse(dtype))

    def with_nullable(self, nullable: bool) -> "Field":
        return dataclasses.replace(self, nullable=nullable)

    def with_metadata(self, **metadata: Any) -> "Field":
        merged = dict(self.metadata)
        merged.update(metadata)
        return dataclasses.replace(self, metadata=merged)

    def coerce(self, value: Any, *, strict: bool = False) -> Any:
        result = coerce(value, self.dtype, strict=strict)
        if result is None and not self.nullable:
            raise TypeCoercionError(value, self.dtype.value, f"column {self.name!r} is not nullable")
        return result

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "type": self.dtype.value}
        if not self.nullable:
            data["nullable"] = False
        if self.description:
            data["description"] = self.description
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | str) -> "Field":
        if isinstance(data, str):
            name, _, type_name = data.partition(":")
            return cls(name.strip(), DataType.parse(type_name.strip() or "any"))
        try:
            name = data["name"]
        except KeyError:
            raise SchemaError("field definition requires a 'name'", details={"field": dict(data)}) from None
        return cls(
            name=name,
            dtype=DataType.parse(data.get("type", data.get("dtype", "any"))),
            nullable=bool(data.get("nullable", True)),
            description=str(data.get("description", "")),
            metadata=dict(data.get("metadata", {})),
        )

    def __str__(self) -> str:
        suffix = "" if self.nullable else " not null"
        return f"{self.name}: {self.dtype.value}{suffix}"


class Schema(Sequence[Field]):
    """An ordered collection of uniquely named fields."""

    __slots__ = ("_fields", "_index")

    def __init__(self, fields: Iterable[Field | Mapping[str, Any] | str] = ()) -> None:
        resolved: list[Field] = []
        index: dict[str, int] = {}
        for item in fields:
            field = item if isinstance(item, Field) else Field.from_dict(item)
            if field.name in index:
                raise SchemaError(f"duplicate column {field.name!r}", details={"column": field.name})
            index[field.name] = len(resolved)
            resolved.append(field)
        self._fields: tuple[Field, ...] = tuple(resolved)
        self._index = index

    # -- construction -----------------------------------------------------

    @classmethod
    def of(cls, **types: DataType | str) -> "Schema":
        """Shorthand: ``Schema.of(id="int", name="string")``."""
        return cls(Field(name, DataType.parse(dtype)) for name, dtype in types.items())

    @classmethod
    def infer(cls, rows: Iterable[Mapping[str, Any]], *, parse_strings: bool = False, sample: int | None = 1000) -> "Schema":
        """Infer a schema from row dictionaries.

        Column order follows first appearance.  With ``parse_strings`` the
        content of string values is inspected (useful for CSV input).
        """
        order: list[str] = []
        values: dict[str, list[Any]] = {}
        nulls: dict[str, bool] = {}
        for count, row in enumerate(rows):
            if sample is not None and count >= sample:
                break
            for key, value in row.items():
                if key not in values:
                    order.append(key)
                    values[key] = []
                    nulls[key] = count > 0  # missing from earlier rows
                values[key].append(value)
                if value is None:
                    nulls[key] = True
            for key in order:
                if key not in row:
                    nulls[key] = True
        fields = []
        for name in order:
            dtype = infer_type(values[name], parse_strings=parse_strings)
            if dtype is DataType.NULL:
                dtype = DataType.ANY
            fields.append(Field(name, dtype, nullable=True))
        return cls(fields)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | Sequence[Any]) -> "Schema":
        if isinstance(data, Mapping):
            if "fields" in data:
                return cls(Field.from_dict(f) for f in data["fields"])
            return cls(Field(name, DataType.parse(t)) for name, t in data.items())
        return cls(Field.from_dict(f) for f in data)

    @classmethod
    def from_json(cls, text: str) -> "Schema":
        return cls.from_dict(json.loads(text))

    # -- sequence protocol --------------------------------------------------

    def __len__(self) -> int:
        return len(self._fields)

    def __iter__(self) -> Iterator[Field]:
        return iter(self._fields)

    def __getitem__(self, key: int | str | slice) -> Any:  # type: ignore[override]
        if isinstance(key, str):
            return self.field(key)
        if isinstance(key, slice):
            return Schema(self._fields[key])
        return self._fields[key]

    def __contains__(self, name: object) -> bool:
        if isinstance(name, Field):
            return name.name in self._index and self._fields[self._index[name.name]] == name
        return name in self._index

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Schema):
            return NotImplemented
        return self._fields == other._fields

    def __hash__(self) -> int:
        return hash(self._fields)

    def __repr__(self) -> str:
        inner = ", ".join(str(f) for f in self._fields)
        return f"Schema({inner})"

    # -- lookup ---------------------------------------------------------------

    @property
    def names(self) -> list[str]:
        return [f.name for f in self._fields]

    @property
    def types(self) -> list[DataType]:
        return [f.dtype for f in self._fields]

    def field(self, name: str) -> Field:
        try:
            return self._fields[self._index[name]]
        except KeyError:
            raise ColumnNotFoundError(name, self.names) from None

    def get(self, name: str, default: Field | None = None) -> Field | None:
        idx = self._index.get(name)
        return default if idx is None else self._fields[idx]

    def index_of(self, name: str) -> int:
        try:
            return self._index[name]
        except KeyError:
            raise ColumnNotFoundError(name, self.names) from None

    def dtype_of(self, name: str) -> DataType:
        return self.field(name).dtype

    def require(self, names: Iterable[str]) -> None:
        """Raise :class:`ColumnNotFoundError` if any name is missing."""
        for name in names:
            if name not in self._index:
                raise ColumnNotFoundError(name, self.names)

    # -- derivation -----------------------------------------------------------

    def select(self, names: Iterable[str]) -> "Schema":
        return Schema(self.field(n) for n in names)

    def drop(self, names: Iterable[str]) -> "Schema":
        dropped = set(names)
        self.require(dropped)
        return Schema(f for f in self._fields if f.name not in dropped)

    def rename(self, mapping: Mapping[str, str]) -> "Schema":
        self.require(mapping)
        return Schema(f.with_name(mapping.get(f.name, f.name)) for f in self._fields)

    def append(self, field: Field) -> "Schema":
        return Schema((*self._fields, field))

    def replace(self, field: Field) -> "Schema":
        """Replace the field with the same name, or append it if absent."""
        if field.name not in self._index:
            return self.append(field)
        return Schema(field if f.name == field.name else f for f in self._fields)

    def with_types(self, **types: DataType | str) -> "Schema":
        self.require(types)
        return Schema(f.with_type(types[f.name]) if f.name in types else f for f in self._fields)

    def merge(self, other: "Schema", *, widen: bool = True) -> "Schema":
        """Union of two schemas; shared columns are widened to a common type."""
        fields = {f.name: f for f in self._fields}
        order = list(self.names)
        for f in other:
            if f.name in fields:
                mine = fields[f.name]
                if mine.dtype is not f.dtype:
                    if not widen:
                        raise SchemaError(
                            f"conflicting types for {f.name!r}: {mine.dtype.value} vs {f.dtype.value}",
                            details={"column": f.name},
                        )
                    mine = mine.with_type(common_supertype(mine.dtype, f.dtype))
                fields[f.name] = mine.with_nullable(mine.nullable or f.nullable)
            else:
                fields[f.name] = f
                order.append(f.name)
        return Schema(fields[n] for n in order)

    def prefixed(self, prefix: str) -> "Schema":
        return Schema(f.with_name(prefix + f.name) for f in self._fields)

    # -- comparison -----------------------------------------------------------

    def diff(self, other: "Schema") -> dict[str, list[str]]:
        """Describe how ``other`` differs from ``self``."""
        added = [n for n in other.names if n not in self._index]
        removed = [n for n in self.names if n not in other]
        changed = [
            n for n in self.names if n in other and self.field(n).dtype is not other.field(n).dtype
        ]
        return {"added": added, "removed": removed, "changed": changed}

    def is_compatible_with(self, other: "Schema") -> bool:
        """True if every column of ``other`` exists here with a castable type."""
        for f in other:
            mine = self.get(f.name)
            if mine is None or not can_cast(mine.dtype, f.dtype):
                return False
        return True

    # -- rows -----------------------------------------------------------------

    def coerce_row(self, row: Mapping[str, Any], *, strict: bool = False, extra: str = "drop") -> dict[str, Any]:
        """Coerce a mapping to this schema.

        ``extra`` controls unknown keys: ``"drop"`` (default), ``"keep"`` or
        ``"error"``.  Missing keys become ``None`` (and fail if not nullable).
        """
        result: dict[str, Any] = {}
        for f in self._fields:
            result[f.name] = f.coerce(row.get(f.name), strict=strict)
        if extra != "drop":
            unknown = [k for k in row if k not in self._index]
            if unknown and extra == "error":
                raise SchemaError(f"unexpected columns: {', '.join(map(repr, unknown))}", details={"columns": unknown})
            if extra == "keep":
                for key in unknown:
                    result[key] = row[key]
        return result

    def to_dict(self) -> dict[str, Any]:
        return {"fields": [f.to_dict() for f in self._fields]}

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    def describe(self) -> str:
        """Multi-line human readable rendering."""
        if not self._fields:
            return "(empty schema)"
        width = max(len(f.name) for f in self._fields)
        lines = []
        for f in self._fields:
            null = "" if f.nullable else "  NOT NULL"
            desc = f"  -- {f.description}" if f.description else ""
            lines.append(f"{f.name.ljust(width)}  {f.dtype.value}{null}{desc}")
        return "\n".join(lines)


EMPTY_SCHEMA = Schema()
