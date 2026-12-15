"""Request and response objects for the HTTP server, plus error mapping.

The server is built on :mod:`http.server`; these classes keep handlers
independent of it so they can be called directly in tests::

    request = Request("GET", "/api/runs", query={"limit": ["5"]})
    response = api.list_runs(request)
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any, Callable, Iterable, Iterator, Mapping
from urllib.parse import parse_qs, urlsplit

from ..cli.output import dumps_json
from ..core.errors import (
    Cancelled,
    ConfigError,
    DuplicateError,
    ExpressionError,
    NotFoundError,
    PipelineError,
    PipewrightError,
    SchemaError,
    ValidationFailed,
)

JSON_TYPE = "application/json; charset=utf-8"
HTML_TYPE = "text/html; charset=utf-8"
TEXT_TYPE = "text/plain; charset=utf-8"
#: Largest request body accepted, in bytes.
MAX_BODY = 8 * 1024 * 1024

#: HTTP status for each library error class; the most specific class wins.
ERROR_STATUS: dict[type[BaseException], int] = {
    NotFoundError: 404,
    DuplicateError: 409,
    ConfigError: 400,
    ExpressionError: 400,
    SchemaError: 422,
    ValidationFailed: 422,
    PipelineError: 422,
    Cancelled: 409,
    PipewrightError: 500,
}


class HTTPError(Exception):
    """An error that becomes a JSON error response with ``status``."""

    def __init__(self, status: int, message: str, *, code: str | None = None, details: Mapping[str, Any] | None = None, headers: Mapping[str, str] | None = None) -> None:
        super().__init__(message)
        self.status = int(status)
        self.message = message
        self.code = code or HTTPStatus(self.status).phrase.lower().replace(" ", "_")
        self.details = dict(details or {})
        self.headers = dict(headers or {})

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload


def status_for(exc: BaseException) -> int:
    """The HTTP status that reports ``exc``."""
    if isinstance(exc, HTTPError):
        return exc.status
    for cls in type(exc).__mro__:
        if cls in ERROR_STATUS:
            return ERROR_STATUS[cls]
    return 500


@dataclass
class Request:
    """One parsed HTTP request; ``params`` holds the values matched from the route."""

    method: str
    path: str
    query: dict[str, list[str]] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    params: dict[str, str] = field(default_factory=dict)
    client: str = ""

    @classmethod
    def from_target(cls, method: str, target: str, headers: Mapping[str, str] | None = None, body: bytes = b"", client: str = "") -> "Request":
        """Build a request from the raw request target (path plus query string)."""
        parts = urlsplit(target)
        return cls(
            method=method.upper(),
            path=parts.path or "/",
            query=parse_qs(parts.query, keep_blank_values=True),
            headers={k.lower(): v for k, v in (headers or {}).items()},
            body=body,
            client=client,
        )

    def header(self, name: str, default: str | None = None) -> str | None:
        return self.headers.get(name.lower(), default)

    def arg(self, name: str, default: Any = None, type: Callable[[str], Any] = str) -> Any:
        """The last value of query parameter ``name`` converted with ``type``; 400 on bad values."""
        values = self.query.get(name)
        if not values or values[-1] == "":
            return default
        try:
            return type(values[-1])
        except (TypeError, ValueError) as exc:
            raise HTTPError(400, f"invalid value for query parameter {name!r}: {values[-1]!r}", code="bad_parameter", details={"parameter": name}) from exc

    def args(self, name: str) -> list[str]:
        """All non-empty values of a repeatable query parameter."""
        return [v for v in self.query.get(name, []) if v]

    def json(self, *, required: bool = True) -> dict[str, Any]:
        """The body parsed as a JSON object (``{}`` when empty and not ``required``)."""
        if not self.body.strip():
            if required:
                raise HTTPError(400, "request body must be a JSON object", code="bad_request")
            return {}
        try:
            data = json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPError(400, f"request body is not valid JSON: {exc}", code="bad_json") from exc
        if not isinstance(data, dict):
            raise HTTPError(400, "request body must be a JSON object", code="bad_request")
        return data


@dataclass
class Response:
    """A response; ``stream`` (an iterator of byte chunks) replaces ``body`` for streaming replies."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    stream: Iterator[bytes] | None = None

    @classmethod
    def json(cls, data: Any, status: int = 200, headers: Mapping[str, str] | None = None) -> "Response":
        body = (dumps_json(data) + "\n").encode("utf-8")
        return cls(status, body, {"Content-Type": JSON_TYPE, **(headers or {})})

    @classmethod
    def html(cls, text: str, status: int = 200) -> "Response":
        return cls(status, text.encode("utf-8"), {"Content-Type": HTML_TYPE})

    @classmethod
    def text(cls, text: str, status: int = 200, content_type: str = TEXT_TYPE) -> "Response":
        return cls(status, text.encode("utf-8"), {"Content-Type": content_type})

    @classmethod
    def event_stream(cls, chunks: Iterable[bytes]) -> "Response":
        """A ``text/event-stream`` response written chunk by chunk."""
        headers = {"Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        return cls(200, b"", headers, iter(chunks))

    @classmethod
    def error(cls, exc: BaseException) -> "Response":
        """The JSON error response for ``exc``; unexpected errors hide their details."""
        status = status_for(exc)
        if isinstance(exc, (HTTPError, PipewrightError)):
            payload = exc.to_dict()
        else:
            payload = {"code": "internal_error", "message": "internal server error"}
        response = cls.json({"error": {**payload, "status": status}}, status)
        if isinstance(exc, HTTPError):
            response.headers.update(exc.headers)
        return response
