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


class JSONPathError(UtilError, ValueError):
    """A JSONPath expression is malformed; ``position`` indexes the offending character."""

    code = "jsonpath_error"

    def __init__(self, message: str, *, path: str | None = None, position: int | None = None) -> None:
        super().__init__(message, details={k: v for k, v in (("path", path), ("position", position)) if v is not None})
        self.path = path
        self.position = position

    def pointer(self) -> str:
        """Render the path with a caret under the offending position."""
        if self.path is None or self.position is None:
            return ""
        return f"{self.path}\n{' ' * self.position}^"


class RetryError(UtilError):
    """All retry attempts were used up (or the deadline passed) without success."""

    code = "retry_exhausted"

    def __init__(self, attempts: int, *, last_exception: BaseException | None = None, last_result: Any = None,
                 elapsed: float = 0.0, reason: str = "attempts exhausted") -> None:
        message = f"gave up after {attempts} attempt(s): {reason}"
        if last_exception is not None:
            message += f"; last error: {type(last_exception).__name__}: {last_exception}"
        super().__init__(message, details={"attempts": attempts, "elapsed": round(elapsed, 3)})
        self.attempts = attempts
        self.last_exception = last_exception
        self.last_result = last_result
        self.elapsed = elapsed


class LockTimeout(UtilError, TimeoutError):
    """A file lock could not be acquired within the requested timeout."""

    code = "lock_timeout"

    def __init__(self, path: str, timeout: float) -> None:
        super().__init__(f"could not acquire lock on {path!r} within {timeout:g}s", details={"path": path})
        self.path = path
        self.timeout = timeout


class RateLimitExceeded(UtilError):
    """A rate limiter refused a request; ``retry_after`` says when to try again."""

    code = "rate_limited"

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"rate limit exceeded; retry after {retry_after:.3f}s", details={"retry_after": retry_after})
        self.retry_after = retry_after
