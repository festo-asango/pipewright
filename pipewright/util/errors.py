"""Exceptions raised by :mod:`pipewright.util` helpers.

All derive from :class:`~pipewright.core.errors.PipewrightError`; input errors
also derive from :class:`ValueError` and lock timeouts from :class:`TimeoutError`.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..core.errors import PipewrightError

__all__ = [
    "EnvFileError", "JSONPathError", "LockTimeout", "ParseError", "RateLimitExceeded", "RetryError",
    "TemplateError", "UtilError",
]


class UtilError(PipewrightError):
    """Base class for errors raised by the general-purpose helpers."""

    code = "util_error"


class ParseError(UtilError, ValueError):
    """Human-oriented input such as a size, a date phrase or a version was malformed."""

    code = "parse_error"

    def __init__(self, message: str, *, text: str | None = None, details: Mapping[str, Any] | None = None) -> None:
        merged = dict(details or {})
        if text is not None:
            merged.setdefault("text", text)
        super().__init__(message, details=merged)
        self.text = text


class EnvFileError(ParseError):
    """A ``.env`` file contains a syntax error or an unresolvable reference."""

    code = "envfile_error"

    def __init__(self, message: str, *, line: int | None = None, origin: str = "<string>") -> None:
        location = f"{origin}, line {line}" if line is not None else origin
        super().__init__(f"{location}: {message}", details={"origin": origin, "line": line})
        self.line = line

    def __str__(self) -> str:
        return self.message


class TemplateError(UtilError):
    """A template failed to compile or render; ``line``/``column`` are 1-based."""

    code = "template_error"

    def __init__(self, message: str, *, name: str = "<template>", line: int | None = None, column: int | None = None) -> None:
        location = name if line is None else f"{name}, line {line}" + (f", column {column}" if column else "")
        super().__init__(f"{location}: {message}", details={"template": name, "line": line, "column": column})
        self.reason = message
        self.line = line
        self.column = column

    def __str__(self) -> str:
        return self.message
