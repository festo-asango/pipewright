"""Exception hierarchy shared by every pipewright subsystem.

All errors raised intentionally by the library derive from
:class:`PipewrightError` so callers can catch a single base class.  Each
subclass carries optional structured context (``details``) that the CLI and
the HTTP server render consistently.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping


class PipewrightError(Exception):
    """Base class for all library errors."""

    code: str = "error"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable representation of the error."""
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = {k: _jsonable(v) for k, v in self.details.items()}
        return payload

    def with_details(self, **extra: Any) -> "PipewrightError":
        """Attach additional context and return ``self`` for chaining."""
        self.details.update(extra)
        return self

    def __str__(self) -> str:
        if not self.details:
            return self.message
        context = ", ".join(f"{k}={v!r}" for k, v in sorted(self.details.items()))
        return f"{self.message} ({context})"


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    return repr(value)


class ConfigError(PipewrightError):
    """Invalid or missing configuration."""

    code = "config_error"


class SchemaError(PipewrightError):
    """A schema is malformed or a table does not match its schema."""

    code = "schema_error"


class TypeCoercionError(SchemaError):
    """A value could not be converted to the requested data type."""

    code = "type_coercion_error"

    def __init__(self, value: Any, target: str, reason: str | None = None) -> None:
        message = f"cannot convert {value!r} to {target}"
        if reason:
            message = f"{message}: {reason}"
        super().__init__(message, details={"value": value, "target": target})
        self.value = value
        self.target = target


class ColumnNotFoundError(SchemaError):
    """A referenced column does not exist."""

    code = "column_not_found"

    def __init__(self, name: str, available: Iterable[str] = ()) -> None:
        available = list(available)
        hint = suggest(name, available)
        message = f"unknown column {name!r}"
        if hint:
            message += f"; did you mean {hint!r}?"
        super().__init__(message, details={"column": name})
        self.name = name
        self.available = available


class NotFoundError(PipewrightError):
    """A named object (connector, transform, dataset, ...) does not exist."""

    code = "not_found"

    def __init__(self, kind: str, name: str, available: Iterable[str] = ()) -> None:
        available = sorted(available)
        hint = suggest(name, available)
        message = f"no {kind} named {name!r}"
        if hint:
            message += f"; did you mean {hint!r}?"
        super().__init__(message, details={"kind": kind, "name": name})
        self.kind = kind
        self.name = name
        self.available = available


class DuplicateError(PipewrightError):
    """An object with the same name is already registered."""

    code = "duplicate"


class ExpressionError(PipewrightError):
    """Lexing, parsing, type checking or evaluating an expression failed."""

    code = "expression_error"

    def __init__(
        self,
        message: str,
        *,
        source: str | None = None,
        position: int | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        merged = dict(details or {})
        if position is not None:
            merged.setdefault("position", position)
        super().__init__(message, details=merged)
        self.source = source
        self.position = position

    def pointer(self) -> str:
        """Render the offending source line with a caret under ``position``."""
        if self.source is None or self.position is None:
            return ""
        line_start = self.source.rfind("\n", 0, self.position) + 1
        line_end = self.source.find("\n", self.position)
        if line_end == -1:
            line_end = len(self.source)
        line = self.source[line_start:line_end]
        caret = " " * (self.position - line_start) + "^"
        return f"{line}\n{caret}"


class QueryError(ExpressionError):
    """A SQL query could not be parsed, planned or executed."""

    code = "query_error"


class ConnectorError(PipewrightError):
    """Reading from a source or writing to a sink failed."""

    code = "connector_error"


class TransformError(PipewrightError):
    """A transform could not be configured or applied."""

    code = "transform_error"


class ValidationFailed(PipewrightError):
    """Data did not satisfy one or more validation rules."""

    code = "validation_failed"

    def __init__(self, message: str, failures: Iterable[Any] = (), **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.failures = list(failures)


class PipelineError(PipewrightError):
    """A pipeline definition is invalid or a run could not proceed."""

    code = "pipeline_error"


class CycleError(PipelineError):
    """The step dependency graph contains a cycle."""

    code = "cycle"

    def __init__(self, cycle: Iterable[str]) -> None:
        cycle = list(cycle)
        super().__init__("dependency cycle: " + " -> ".join(cycle), details={"cycle": cycle})
        self.cycle = cycle


class StepFailed(PipelineError):
    """A pipeline step raised an exception or returned an invalid result."""

    code = "step_failed"

    def __init__(self, step: str, cause: BaseException | None = None, attempts: int = 1) -> None:
        reason = f": {cause}" if cause is not None else ""
        super().__init__(
            f"step {step!r} failed after {attempts} attempt(s){reason}",
            details={"step": step, "attempts": attempts},
        )
        self.step = step
        self.cause = cause
        self.attempts = attempts


class Cancelled(PipewrightError):
    """A run was cancelled before it finished."""

    code = "cancelled"


class SchedulerError(PipewrightError):
    """A schedule expression or the scheduler loop failed."""

    code = "scheduler_error"


class CatalogError(PipewrightError):
    """The metadata catalog could not be read or written."""

    code = "catalog_error"


class PluginError(PipewrightError):
    """A plugin could not be discovered or loaded."""

    code = "plugin_error"
