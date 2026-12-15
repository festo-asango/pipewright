"""Abstract base classes every pluggable component implements.

These contracts are intentionally small.  Concrete implementations live in
``pipewright.io`` (sources and sinks), ``pipewright.transforms`` and
``pipewright.validate``; the pipeline runner only depends on what is defined
here.
"""

from __future__ import annotations

import abc
import dataclasses
import inspect
from typing import Any, ClassVar, Iterator, Mapping

from .errors import ConfigError
from .schema import Schema
from .table import Table


class Configurable:
    """Mixin providing ``from_options`` construction from plain dictionaries.

    Subclasses declare their constructor normally; ``from_options`` validates
    that required keyword arguments are present and rejects unknown keys with
    a helpful :class:`ConfigError`.
    """

    name: ClassVar[str] = ""

    @classmethod
    def option_names(cls) -> tuple[list[str], list[str]]:
        """Return ``(required, optional)`` constructor parameter names."""
        signature = inspect.signature(cls.__init__)
        required: list[str] = []
        optional: list[str] = []
        for param in list(signature.parameters.values())[1:]:
            if param.kind in (param.VAR_KEYWORD, param.VAR_POSITIONAL):
                continue
            (required if param.default is param.empty else optional).append(param.name)
        return required, optional

    @classmethod
    def accepts_extra_options(cls) -> bool:
        signature = inspect.signature(cls.__init__)
        return any(p.kind is p.VAR_KEYWORD for p in signature.parameters.values())

    @classmethod
    def from_options(cls, options: Mapping[str, Any] | None = None, **kwargs: Any) -> "Configurable":
        merged = dict(options or {})
        merged.update(kwargs)
        merged.pop("type", None)
        required, optional = cls.option_names()
        missing = [name for name in required if name not in merged]
        if missing:
            raise ConfigError(
                f"{cls.name or cls.__name__} is missing required option(s): {', '.join(missing)}",
                details={"component": cls.name or cls.__name__, "missing": missing},
            )
        if not cls.accepts_extra_options():
            known = set(required) | set(optional)
            unknown = sorted(k for k in merged if k not in known)
            if unknown:
                raise ConfigError(
                    f"{cls.name or cls.__name__} got unknown option(s): {', '.join(unknown)}",
                    details={"component": cls.name or cls.__name__, "unknown": unknown, "allowed": sorted(known)},
                )
        try:
            return cls(**merged)
        except TypeError as exc:
            raise ConfigError(f"invalid options for {cls.name or cls.__name__}: {exc}") from exc


class Source(Configurable, abc.ABC):
    """Produces tables, e.g. by reading a file or querying a database."""

    @abc.abstractmethod
    def read(self, ctx: Any = None) -> Table:
        """Read the entire source into a table."""

    def iter_batches(self, batch_size: int = 10_000, ctx: Any = None) -> Iterator[Table]:
        """Yield the source in chunks; the default reads everything first."""
        yield from self.read(ctx).batches(batch_size)

    def schema(self) -> Schema | None:
        """Schema if known without reading the data, else ``None``."""
        return None

    def describe(self) -> dict[str, Any]:
        return {"type": self.name or type(self).__name__}


@dataclasses.dataclass
class WriteResult:
    """Outcome of a :meth:`Sink.write` call."""

    rows_written: int
    target: str = ""
    bytes_written: int | None = None
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)


class Sink(Configurable, abc.ABC):
    """Consumes tables, e.g. writing them to a file or database."""

    @abc.abstractmethod
    def write(self, table: Table, ctx: Any = None) -> WriteResult:
        """Persist ``table`` and report what was written."""

    def describe(self) -> dict[str, Any]:
        return {"type": self.name or type(self).__name__}


class Transform(Configurable, abc.ABC):
    """A pure function from one table to another."""

    @abc.abstractmethod
    def apply(self, table: Table, ctx: Any = None) -> Table:
        """Return the transformed table."""

    def output_schema(self, input_schema: Schema) -> Schema | None:
        """Predict the output schema without data, if possible."""
        return None

    def __call__(self, table: Table, ctx: Any = None) -> Table:
        return self.apply(table, ctx)

    def describe(self) -> dict[str, Any]:
        return {"type": self.name or type(self).__name__}


class MultiInputTransform(Transform):
    """A transform combining several named input tables (e.g. joins)."""

    inputs: ClassVar[tuple[str, ...]] = ("left", "right")

    @abc.abstractmethod
    def apply_many(self, tables: Mapping[str, Table], ctx: Any = None) -> Table:
        """Combine the named tables."""

    def apply(self, table: Table, ctx: Any = None) -> Table:
        raise ConfigError(f"{self.name or type(self).__name__} requires inputs: {', '.join(self.inputs)}")
