"""Column selection specifications.

Many transforms operate on "some columns".  A selection spec may be:

* an exact name: ``"amount"``;
* a glob pattern: ``"price_*"`` or ``"col_?"``;
* a regular expression: ``"re:^q[1-4]_"`` (also ``"regex:"``);
* a type selector: ``"type:numeric"``, ``"type:int,float"``, ``"type:temporal"``;
* ``"*"`` for every column;
* an exclusion: any of the above prefixed with ``!`` (``"!id"``, ``"!re:^_"``);
* a list of the above (order is preserved: explicit names come out in the
  order given, patterns expand in schema order);
* a mapping with keys ``names``, ``pattern``, ``regex``, ``dtype`` and
  ``exclude``;
* a callable taking a :class:`~pipewright.core.schema.Field` and returning a bool.

Specs consisting only of exclusions start from all columns, so ``"!id"``
means "every column except ``id``".
"""

from __future__ import annotations

import dataclasses
import fnmatch
import re
from typing import Any, Callable, Iterable, Mapping, Sequence, Union

from ..core.errors import ColumnNotFoundError, TransformError, TypeCoercionError
from ..core.schema import Field, Schema
from ..core.types import NUMERIC_TYPES, TEMPORAL_TYPES, DataType

_GLOB_CHARS = frozenset("*?[")

#: Named groups of data types usable in ``type:`` selectors.
DTYPE_GROUPS: dict[str, frozenset[DataType]] = {
    "numeric": frozenset(NUMERIC_TYPES),
    "number": frozenset(NUMERIC_TYPES),
    "temporal": frozenset(TEMPORAL_TYPES),
    "nested": frozenset({DataType.LIST, DataType.MAP}),
    "text": frozenset({DataType.STRING}),
    "integer_like": frozenset({DataType.INT, DataType.BOOL}),
}


def parse_dtypes(spec: str | DataType | Iterable[str | DataType]) -> frozenset[DataType]:
    """Resolve a type name, group name or list of them into a set of types."""
    if isinstance(spec, DataType):
        return frozenset({spec})
    items = spec.split(",") if isinstance(spec, str) else list(spec)
    result: set[DataType] = set()
    for item in items:
        if isinstance(item, DataType):
            result.add(item)
            continue
        key = str(item).strip().lower()
        if key in DTYPE_GROUPS:
            result |= DTYPE_GROUPS[key]
            continue
        try:
            result.add(DataType.parse(key))
        except TypeCoercionError:
            raise TransformError(f"unknown type selector {item!r}", details={"selector": item}) from None
    return frozenset(result)


@dataclasses.dataclass(frozen=True)
class _Matcher:
    """One element of a selection: how to match and what was written."""

    kind: str  # name | glob | regex | dtype | all | predicate
    value: Any
    text: str

    def matches(self, field: Field) -> bool:
        if self.kind == "all":
            return True
        if self.kind == "name":
            return field.name == self.value
        if self.kind == "glob":
            return fnmatch.fnmatchcase(field.name, self.value)
        if self.kind == "regex":
            return self.value.search(field.name) is not None
        if self.kind == "dtype":
            return field.dtype in self.value
        return bool(self.value(field))
