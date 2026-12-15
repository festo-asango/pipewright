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


class RequestHandler(BaseHTTPRequestHandler):
    """Adapter from :mod:`http.server` to :meth:`App.handle`."""

    server: "AppServer"
    protocol_version = "HTTP/1.1"
    server_version = "pipewright"

    def _serve(self) -> None:
        started = time.perf_counter()
        response = self._response()
        self.send_response(response.status)
        streaming = response.stream is not None
        headers = dict(response.headers)
        if streaming:
            headers["Connection"] = "close"
            self.close_connection = True
        else:
            headers["Content-Length"] = str(len(response.body))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        sent = 0
        try:
            if streaming:
                for chunk in response.stream:  # type: ignore[union-attr]
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    sent += len(chunk)
            elif self.command != "HEAD":
                self.wfile.write(response.body)
                sent = len(response.body)
        except (BrokenPipeError, ConnectionResetError):
            log.debug("client went away during %s %s", self.command, self.path)
        finally:
            close = getattr(response.stream, "close", None)
            if callable(close):
                close()
        elapsed = (time.perf_counter() - started) * 1000
        log.info("%s %s %s %d %dB %.1fms", self.client_address[0], self.command, self.path, response.status, sent, elapsed)

    def _response(self) -> Response:
        length = self.headers.get("Content-Length")
        try:
            size = int(length) if length else 0
        except ValueError:
            return Response.error(HTTPError(400, "invalid Content-Length header"))
        if size > MAX_BODY:
            self.close_connection = True
            return Response.error(HTTPError(413, f"request body exceeds {MAX_BODY} bytes", code="body_too_large"))
        body = self.rfile.read(size) if size else b""
        request = Request.from_target(self.command, self.path, dict(self.headers.items()), body, client=self.client_address[0])
        return self.server.app.handle(request)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _serve

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - signature of the base class
        log.debug("%s - %s", self.address_string(), format % args)


class AppServer(ThreadingHTTPServer):
    """A threading HTTP server bound to one :class:`App`."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, app: App, host: str = "127.0.0.1", port: int = 8750) -> None:
        self.app = app
        super().__init__((host, port), RequestHandler)

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


@dataclass
class RunningServer:
    """A server running in a background thread; ``stop()`` shuts it down."""

    server: AppServer
    thread: threading.Thread

    @property
    def url(self) -> str:
        return self.server.url

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def __enter__(self) -> "RunningServer":
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def start_in_thread(app: App, host: str = "127.0.0.1", port: int = 0) -> RunningServer:
    """Serve ``app`` from a daemon thread; port 0 picks a free port."""
    server = AppServer(app, host, port)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, name="pipewright-server", daemon=True)
    thread.start()
    return RunningServer(server, thread)
