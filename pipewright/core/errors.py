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
