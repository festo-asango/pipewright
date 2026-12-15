"""Scalar function metadata and registration.

Every built-in function is a :class:`ScalarFunction` registered in
:data:`pipewright.core.registry.FUNCTIONS`.  Besides the implementation it
records a signature (parameter names, accepted type groups, optional and
variadic parameters), a return-type rule, whether it is deterministic and how
it treats nulls.  The type checker uses this metadata to validate calls and
infer result types; the optimizer only folds deterministic functions.

Registered objects are callable with plain values, so other subsystems (the
SQL engine, transforms) can use ``FUNCTIONS.get("upper")("abc")`` directly.
Plain Python callables registered by plugins are also accepted: they are
wrapped by :func:`resolve` with a signature derived from introspection.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any, Callable, Sequence

from ...core.errors import ExpressionError
from ...core.registry import FUNCTIONS
from ...core.types import DataType, common_supertype

#: Type groups usable in parameter specs, mapped to the accepted data types.
#: ``None`` means every type is accepted.
TYPE_GROUPS: dict[str, frozenset[DataType] | None] = {
    "any": None,
    "string": frozenset({DataType.STRING}),
    "text": frozenset(set(DataType) - {DataType.LIST, DataType.MAP}),
    "int": frozenset({DataType.INT, DataType.BOOL}),
    "number": frozenset({DataType.INT, DataType.FLOAT, DataType.DECIMAL, DataType.BOOL}),
    "bool": frozenset({DataType.BOOL, DataType.INT}),
    "date": frozenset({DataType.DATE, DataType.DATETIME, DataType.STRING}),
    "datetime": frozenset({DataType.DATE, DataType.DATETIME, DataType.STRING, DataType.INT, DataType.FLOAT}),
    "time": frozenset({DataType.TIME, DataType.DATETIME, DataType.STRING}),
    "duration": frozenset({DataType.DURATION, DataType.INT, DataType.FLOAT}),
    "list": frozenset({DataType.LIST}),
    "map": frozenset({DataType.MAP, DataType.STRING}),
    "sized": frozenset({DataType.STRING, DataType.LIST, DataType.MAP, DataType.BYTES}),
    "bytes": frozenset({DataType.BYTES, DataType.STRING}),
}

#: Sentinel passed to argument validators for non-constant arguments.
UNKNOWN = object()

ReturnRule = DataType | Callable[[Sequence[DataType]], DataType]


@dataclasses.dataclass(frozen=True)
class Param:
    """One declared parameter of a :class:`ScalarFunction`."""

    name: str
    group: str = "any"
    optional: bool = False
    variadic: bool = False

    @classmethod
    def parse(cls, spec: str) -> "Param":
        """Parse ``"name:group"`` with an optional ``?`` (optional) or ``...`` (variadic) suffix."""
        text = spec.strip()
        variadic = text.endswith("...")
        if variadic:
            text = text[:-3]
        optional = text.endswith("?")
        if optional:
            text = text[:-1]
        name, _, group = text.partition(":")
        group = group or "any"
        if group not in TYPE_GROUPS:
            raise ValueError(f"unknown parameter type group {group!r} in {spec!r}")
        return cls(name.strip(), group, optional, variadic)

    def accepts(self, dtype: DataType) -> bool:
        if dtype in (DataType.ANY, DataType.NULL):
            return True
        allowed = TYPE_GROUPS[self.group]
        return allowed is None or dtype in allowed

    def __str__(self) -> str:
        marker = "..." if self.variadic else "?" if self.optional else ""
        return f"{self.name}{marker}: {self.group}"
