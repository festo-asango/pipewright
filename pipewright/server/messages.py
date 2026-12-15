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
