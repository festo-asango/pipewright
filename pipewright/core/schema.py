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
