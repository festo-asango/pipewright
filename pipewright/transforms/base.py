"""Base classes and option helpers shared by every table transform.

:class:`TableTransform` and :class:`MultiTableTransform` wrap the abstract
core interfaces with the behaviour every concrete transform needs: input type
checks, cooperative cancellation and row-count metrics recorded on the
:class:`~pipewright.core.context.RunContext` when one is supplied.  Concrete
classes implement :meth:`TableTransform.process` (or
:meth:`MultiTableTransform.process_many`) instead of ``apply``.
"""

from __future__ import annotations

import abc
import time
from typing import Any, ClassVar, Iterable, Mapping

from ..core.errors import TransformError, TypeCoercionError
from ..core.interfaces import MultiInputTransform, Transform
from ..core.schema import Schema
from ..core.table import Row, Table
from ..core.types import DataType, infer_type


def check_cancelled(ctx: Any) -> None:
    """Raise :class:`~pipewright.core.errors.Cancelled` if the run was cancelled."""
    check = getattr(ctx, "check_cancelled", None)
    if callable(check):
        check()


def record_metrics(ctx: Any, label: str, rows_in: Mapping[str, int], rows_out: int, seconds: float) -> None:
    """Record row counts and timing for one transform invocation.

    Counters are named ``transform.<label>.rows_in`` / ``rows_out`` /
    ``calls``; multi-input transforms additionally get one
    ``rows_in.<input>`` counter per input.  Does nothing without a context.
    """
    metrics = getattr(ctx, "metrics", None)
    if metrics is None:
        return
    prefix = f"transform.{label}"
    metrics.incr(f"{prefix}.calls")
    metrics.incr(f"{prefix}.rows_in", sum(rows_in.values()))
    if len(rows_in) > 1:
        for name, count in rows_in.items():
            metrics.incr(f"{prefix}.rows_in.{name}", count)
    metrics.incr(f"{prefix}.rows_out", rows_out)
    metrics.observe(f"{prefix}.seconds", seconds)


def incr_metric(ctx: Any, name: str, amount: float = 1) -> None:
    """Increment an arbitrary counter if a context with metrics is present."""
    metrics = getattr(ctx, "metrics", None)
    if metrics is not None and amount:
        metrics.incr(name, amount)


class _Describable:
    """Mixin rendering constructor options for :meth:`describe`."""

    name: ClassVar[str]

    @property
    def label(self) -> str:
        """Registered name, or the class name for unregistered subclasses."""
        return self.name or type(self).__name__

    def describe(self) -> dict[str, Any]:
        """Type name plus the options this instance was configured with."""
        required, optional = self.option_names()  # type: ignore[attr-defined]
        options: dict[str, Any] = {}
        for option in (*required, *optional):
            if hasattr(self, option):
                options[option] = _describe_value(getattr(self, option))
        return {"type": self.label, "options": options}


def _describe_value(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Mapping):
        return {str(k): _describe_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_describe_value(v) for v in value]
    describe = getattr(value, "describe", None)
    if callable(describe):
        try:
            return describe()
        except TypeError:
            pass
    if callable(value):
        return f"<callable {getattr(value, '__name__', type(value).__name__)}>"
    return repr(value)


class TableTransform(_Describable, Transform):
    """Base class for single-input transforms.

    Subclasses implement :meth:`process`.  :meth:`apply` validates the input,
    honours cancellation and records metrics around it.
    """

    def apply(self, table: Table, ctx: Any = None) -> Table:
        if not isinstance(table, Table):
            raise TransformError(
                f"{self.label} expects a Table, got {type(table).__name__}", details={"transform": self.label}
            )
        check_cancelled(ctx)
        started = time.perf_counter()
        result = self.process(table, ctx)
        record_metrics(ctx, self.label, {"input": table.num_rows}, result.num_rows, time.perf_counter() - started)
        return result

    @abc.abstractmethod
    def process(self, table: Table, ctx: Any = None) -> Table:
        """Compute the output table; ``ctx`` may be ``None``."""


class MultiTableTransform(_Describable, MultiInputTransform):
    """Base class for transforms combining several named inputs."""

    #: When true, inputs beyond :attr:`inputs` are accepted (e.g. unions).
    variadic: bool = False

    def apply_many(self, tables: Mapping[str, Table], ctx: Any = None) -> Table:
        self.require_inputs(tables)
        check_cancelled(ctx)
        started = time.perf_counter()
        result = self.process_many(tables, ctx)
        counts = {name: table.num_rows for name, table in tables.items()}
        record_metrics(ctx, self.label, counts, result.num_rows, time.perf_counter() - started)
        return result

    def require_inputs(self, tables: Mapping[str, Table]) -> None:
        """Check that every declared input is present and is a table."""
        if not self.variadic:
            missing = [name for name in self.inputs if name not in tables]
            if missing:
                raise TransformError(
                    f"{self.label} is missing input(s): {', '.join(missing)}",
                    details={"transform": self.label, "missing": missing, "given": sorted(tables)},
                )
        elif not tables:
            raise TransformError(f"{self.label} needs at least one input table", details={"transform": self.label})
        for name, table in tables.items():
            if not isinstance(table, Table):
                raise TransformError(
                    f"{self.label} input {name!r} is not a Table (got {type(table).__name__})",
                    details={"transform": self.label, "input": name},
                )

    @abc.abstractmethod
    def process_many(self, tables: Mapping[str, Table], ctx: Any = None) -> Table:
        """Combine the named input tables."""

    def output_schema_many(self, schemas: Mapping[str, Schema]) -> Schema | None:
        """Predict the output schema from the input schemas, if possible."""
        return None


# -- option validation -------------------------------------------------------


def as_list(value: Any, option: str, *, allow_empty: bool = True) -> list[str]:
    """Normalise a column-name option given as a string or a sequence of strings."""
    if value is None:
        items: list[str] = []
    elif isinstance(value, str):
        items = [value]
    elif isinstance(value, Iterable) and not isinstance(value, Mapping):
        items = list(value)
    else:
        raise TransformError(f"option {option!r} must be a column name or a list of names", details={option: value})
    for item in items:
        if not isinstance(item, str) or not item:
            raise TransformError(f"option {option!r} must contain non-empty strings", details={option: value})
    if not allow_empty and not items:
        raise TransformError(f"option {option!r} must name at least one column")
    return items


def check_choice(value: Any, choices: Iterable[str], option: str) -> str:
    """Validate an enumerated option (case-insensitive) and return it lower-cased."""
    allowed = list(choices)
    normalised = str(value).strip().lower() if value is not None else ""
    if normalised not in allowed:
        raise TransformError(
            f"option {option!r} must be one of {', '.join(allowed)}; got {value!r}",
            details={option: value, "allowed": allowed},
        )
    return normalised


def check_int(value: Any, option: str, *, minimum: int | None = 0, allow_none: bool = False) -> int | None:
    """Validate an integer option with an optional lower bound."""
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TransformError(f"option {option!r} must be an integer, got {value!r}", details={option: value})
    if minimum is not None and value < minimum:
        raise TransformError(f"option {option!r} must be >= {minimum}, got {value}", details={option: value})
    return value


def check_fraction(value: Any, option: str) -> float:
    """Validate a number in ``[0, 1]``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TransformError(f"option {option!r} must be a number between 0 and 1", details={option: value})
    if not 0 <= value <= 1:
        raise TransformError(f"option {option!r} must be between 0 and 1, got {value}", details={option: value})
    return float(value)


def parse_dtype(value: Any, option: str) -> DataType:
    """Resolve a type name, re-raising unknown names as :class:`TransformError`."""
    try:
        return DataType.parse(value)
    except TypeCoercionError as exc:
        raise TransformError(f"option {option!r} has unknown type {value!r}", details={option: value}) from exc


# -- schema and row helpers -------------------------------------------------


def infer_dtype(values: Iterable[Any], hint: DataType | None = None) -> DataType:
    """Use ``hint`` unless it is ``ANY``/``None``; otherwise infer from values."""
    if hint is not None and hint is not DataType.ANY:
        return hint
    dtype = infer_type(values)
    return DataType.ANY if dtype is DataType.NULL else dtype


def rows_for(schema: Schema, rows: Iterable[Mapping[str, Any]]) -> list[Row]:
    """Re-key rows into schema order (missing keys become ``None``)."""
    names = schema.names
    return [{name: row.get(name) for name in names} for row in rows]


def make_table(schema: Schema, rows: Iterable[Mapping[str, Any]]) -> Table:
    """Build a table from rows whose keys may be in any order."""
    return Table(schema, rows_for(schema, rows), validate=False)
