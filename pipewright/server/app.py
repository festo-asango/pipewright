"""The application object and its :mod:`http.server` adapter.

:class:`App` turns a :class:`~.messages.Request` into a
:class:`~.messages.Response`: it checks the bearer token, answers CORS
preflights, dispatches through the :class:`~.router.Router`, maps errors to
JSON error bodies and logs one line per request.  :class:`AppServer` serves
an app with a :class:`~http.server.ThreadingHTTPServer`; :func:`start_in_thread`
runs one in the background, which is how the tests use it.
"""

from __future__ import annotations

import hmac
import logging
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterable

from .messages import MAX_BODY, HTTPError, Request, Response
from .router import Router

log = logging.getLogger("pipewright.server")

#: Paths served without a token (the dashboard page itself asks for one).
PUBLIC_PATHS = frozenset({"/", "/api/health"})


class App:
    """Request processing shared by every transport.

    ``token`` enables bearer authentication for everything except
    :data:`PUBLIC_PATHS`; the token may also be passed as ``?token=`` because
    browsers cannot set headers on ``EventSource`` connections.
    ``cors_origins`` lists allowed browser origins (``"*"`` for any).
    """

    def __init__(self, router: Router | None = None, *, token: str | None = None, cors_origins: Iterable[str] = ()) -> None:
        self.router = router or Router()
        self.token = token or None
        self.cors_origins = tuple(cors_origins)

    def authorize(self, request: Request) -> None:
        """Raise a 401 :class:`HTTPError` unless the request carries the token."""
        if self.token is None or request.path in PUBLIC_PATHS or request.method == "OPTIONS":
            return
        supplied = ""
        header = request.header("authorization") or ""
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer":
            supplied = value.strip()
        elif request.arg("token"):
            supplied = request.arg("token")
        if not supplied or not hmac.compare_digest(supplied.encode("utf-8"), self.token.encode("utf-8")):
            raise HTTPError(401, "missing or invalid bearer token", code="unauthorized", headers={"WWW-Authenticate": 'Bearer realm="pipewright"'})

    def cors_headers(self, request: Request) -> dict[str, str]:
        origin = request.header("origin")
        if not origin or not self.cors_origins:
            return {}
        if "*" in self.cors_origins:
            allowed = "*"
        elif origin in self.cors_origins:
            allowed = origin
        else:
            return {}
        headers = {"Access-Control-Allow-Origin": allowed, "Access-Control-Allow-Headers": "Authorization, Content-Type"}
        if allowed != "*":
            headers["Vary"] = "Origin"
        return headers

    def handle(self, request: Request) -> Response:
        """The response to ``request``; never raises."""
        try:
            if request.method == "OPTIONS":
                allowed = self.router.allowed_methods(request.path)
                if not allowed:
                    raise HTTPError(404, f"no route for {request.path}", code="not_found")
                response = Response(204, headers={"Allow": ", ".join(allowed + ["OPTIONS"]), "Access-Control-Allow-Methods": ", ".join(allowed)})
            else:
                self.authorize(request)
                response = self.router.dispatch(request)
        except Exception as exc:
            response = Response.error(exc)
            if response.status >= 500 and not isinstance(exc, HTTPError):
                log.exception("error handling %s %s", request.method, request.path)
        response.headers.update(self.cors_headers(request))
        return response
