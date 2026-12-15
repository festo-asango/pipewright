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
