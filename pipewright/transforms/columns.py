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


def _matcher_from_string(text: str) -> _Matcher:
    stripped = text.strip()
    if not stripped:
        raise TransformError("empty column selector")
    lowered = stripped.lower()
    if stripped == "*":
        return _Matcher("all", None, stripped)
    for prefix in ("re:", "regex:"):
        if lowered.startswith(prefix):
            pattern = stripped[len(prefix):]
            try:
                return _Matcher("regex", re.compile(pattern), stripped)
            except re.error as exc:
                raise TransformError(f"invalid column regex {pattern!r}: {exc}", details={"selector": text}) from None
    for prefix in ("type:", "dtype:"):
        if lowered.startswith(prefix):
            return _Matcher("dtype", parse_dtypes(stripped[len(prefix):]), stripped)
    if any(ch in _GLOB_CHARS for ch in stripped):
        return _Matcher("glob", stripped, stripped)
    # Exact names are not stripped: column names may carry spaces.
    return _Matcher("name", text, text)


SelectorSpec = Union[str, Sequence[Any], Mapping[str, Any], Callable[[Field], bool], "ColumnSelector", None]


class ColumnSelector:
    """A parsed selection spec that resolves to column names for a schema."""

    def __init__(self, include: Sequence[_Matcher] = (), exclude: Sequence[_Matcher] = ()) -> None:
        self.include = tuple(include)
        self.exclude = tuple(exclude)

    @classmethod
    def all(cls) -> "ColumnSelector":
        return cls([_Matcher("all", None, "*")])

    @classmethod
    def parse(cls, spec: SelectorSpec) -> "ColumnSelector":
        """Parse any supported spec form (see module docstring)."""
        if isinstance(spec, ColumnSelector):
            return spec
        if spec is None:
            return cls()
        include: list[_Matcher] = []
        exclude: list[_Matcher] = []
        cls._collect(spec, include, exclude)
        return cls(include, exclude)

    @classmethod
    def _collect(cls, spec: Any, include: list[_Matcher], exclude: list[_Matcher]) -> None:
        if isinstance(spec, ColumnSelector):
            include.extend(spec.include)
            exclude.extend(spec.exclude)
        elif isinstance(spec, str):
            if spec.startswith("!") and len(spec) > 1:
                exclude.append(_matcher_from_string(spec[1:]))
            else:
                include.append(_matcher_from_string(spec))
        elif isinstance(spec, Mapping):
            cls._collect_mapping(spec, include, exclude)
        elif callable(spec):
            include.append(_Matcher("predicate", spec, getattr(spec, "__name__", "<predicate>")))
        elif isinstance(spec, Iterable):
            for item in spec:
                cls._collect(item, include, exclude)
        else:
            raise TransformError(f"invalid column selector {spec!r}", details={"selector": repr(spec)})

    @classmethod
    def _collect_mapping(cls, spec: Mapping[str, Any], include: list[_Matcher], exclude: list[_Matcher]) -> None:
        known = {"names", "columns", "pattern", "patterns", "glob", "regex", "dtype", "dtypes", "type", "exclude"}
        unknown = sorted(set(spec) - known)
        if unknown:
            raise TransformError(
                f"unknown column selector key(s): {', '.join(unknown)}", details={"allowed": sorted(known)}
            )
        for key in ("names", "columns"):
            for name in _strings(spec.get(key)):
                include.append(_Matcher("name", name, name))
        for key in ("pattern", "patterns", "glob"):
            for pattern in _strings(spec.get(key)):
                include.append(_Matcher("glob", pattern, pattern))
        for pattern in _strings(spec.get("regex")):
            include.append(_matcher_from_string("re:" + pattern))
        for key in ("dtype", "dtypes", "type"):
            if spec.get(key) is not None:
                include.append(_Matcher("dtype", parse_dtypes(spec[key]), f"type:{spec[key]}"))
        if spec.get("exclude") is not None:
            excluded = cls.parse(spec["exclude"])
            exclude.extend(excluded.include)

    @property
    def is_empty(self) -> bool:
        return not self.include and not self.exclude

    def resolve(self, schema: Schema, *, ignore_missing: bool = False, allow_empty: bool = True) -> list[str]:
        """Return the selected column names.

        Exact names missing from ``schema`` raise :class:`ColumnNotFoundError`
        unless ``ignore_missing``; an empty result raises
        :class:`TransformError` unless ``allow_empty``.
        """
        include = self.include or ((_Matcher("all", None, "*"),) if self.exclude else ())
        selected: list[str] = []
        seen: set[str] = set()
        for matcher in include:
            if matcher.kind == "name":
                if matcher.value not in schema:
                    if ignore_missing:
                        continue
                    raise ColumnNotFoundError(matcher.value, schema.names)
                candidates: Iterable[str] = (matcher.value,)
            else:
                candidates = (f.name for f in schema if matcher.matches(f))
            for name in candidates:
                if name not in seen:
                    seen.add(name)
                    selected.append(name)
        if self.exclude:
            selected = [n for n in selected if not any(m.matches(schema.field(n)) for m in self.exclude)]
        if not selected and not allow_empty:
            raise TransformError(
                f"column selector {self.describe()!r} matched no columns",
                details={"selector": self.describe(), "available": schema.names},
            )
        return selected

    def describe(self) -> str:
        parts = [m.text for m in self.include] + [f"!{m.text}" for m in self.exclude]
        return ", ".join(parts) if parts else "<none>"

    def __repr__(self) -> str:
        return f"ColumnSelector({self.describe()})"


def _strings(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def select_columns(
    schema: Schema,
    spec: SelectorSpec,
    *,
    default_all: bool = False,
    ignore_missing: bool = False,
    allow_empty: bool = True,
) -> list[str]:
    """Resolve ``spec`` against ``schema``.

    ``None`` (or an empty spec) selects nothing, or every column when
    ``default_all`` is true.
    """
    selector = ColumnSelector.parse(spec)
    if selector.is_empty:
        if default_all:
            return list(schema.names)
        if not allow_empty:
            raise TransformError("no columns were selected", details={"available": schema.names})
        return []
    return selector.resolve(schema, ignore_missing=ignore_missing, allow_empty=allow_empty)


def require_dtype(schema: Schema, name: str, allowed: Iterable[DataType], purpose: str) -> DataType:
    """Check that column ``name`` has a type in ``allowed`` (``ANY`` always passes)."""
    dtype = schema.field(name).dtype
    allowed = frozenset(allowed)
    if dtype is not DataType.ANY and dtype is not DataType.NULL and dtype not in allowed:
        names = ", ".join(sorted(t.value for t in allowed))
        raise TransformError(
            f"{purpose} needs column {name!r} to be {names}, but it is {dtype.value}",
            details={"column": name, "dtype": dtype.value},
        )
    return dtype
