"""Method and path routing with ``{name}`` placeholders.

::

    router = Router()

    @router.get("/api/datasets/{name}")
    def show(request):
        return Response.json({"name": request.params["name"]})

    handler, params = router.match("GET", "/api/datasets/orders")

A placeholder matches one path segment; ``{name:path}`` matches the rest of
the path, slashes included.  Matched values are URL-decoded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import unquote

from ..core.errors import ConfigError
from .messages import HTTPError, Request, Response

Handler = Callable[[Request], Response]

_PLACEHOLDER = re.compile(r"\{([A-Za-z_]\w*)(?::(path))?\}")
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def compile_pattern(pattern: str) -> re.Pattern[str]:
    """The regular expression matching paths of ``pattern``."""
    if not pattern.startswith("/"):
        raise ConfigError(f"route pattern must start with '/': {pattern!r}")
    parts: list[str] = []
    position = 0
    for match in _PLACEHOLDER.finditer(pattern):
        parts.append(re.escape(pattern[position : match.start()]))
        segment = ".+" if match.group(2) else "[^/]+"
        parts.append(f"(?P<{match.group(1)}>{segment})")
        position = match.end()
    parts.append(re.escape(pattern[position:]))
    return re.compile("^" + "".join(parts) + "/?$" if pattern != "/" else "^/$")


@dataclass(frozen=True)
class Route:
    """One registered route."""

    method: str
    pattern: str
    handler: Handler
    regex: re.Pattern[str]
    name: str = ""

    def match(self, path: str) -> dict[str, str] | None:
        found = self.regex.match(path)
        if found is None:
            return None
        return {key: unquote(value) for key, value in found.groupdict().items()}


class Router:
    """Routes requests to handlers; unknown paths are 404, wrong methods 405."""

    def __init__(self) -> None:
        self.routes: list[Route] = []

    def add(self, method: str, pattern: str, handler: Handler, *, name: str = "") -> Route:
        method = method.upper()
        if method not in METHODS:
            raise ConfigError(f"unsupported HTTP method {method!r}", details={"methods": list(METHODS)})
        if any(r.method == method and r.pattern == pattern for r in self.routes):
            raise ConfigError(f"route {method} {pattern} is already registered")
        route = Route(method, pattern, handler, compile_pattern(pattern), name or getattr(handler, "__name__", ""))
        self.routes.append(route)
        return route

    def route(self, method: str, pattern: str) -> Callable[[Handler], Handler]:
        """Decorator form of :meth:`add`."""

        def decorator(handler: Handler) -> Handler:
            self.add(method, pattern, handler)
            return handler

        return decorator

    def get(self, pattern: str) -> Callable[[Handler], Handler]:
        return self.route("GET", pattern)

    def post(self, pattern: str) -> Callable[[Handler], Handler]:
        return self.route("POST", pattern)

    def delete(self, pattern: str) -> Callable[[Handler], Handler]:
        return self.route("DELETE", pattern)

    def allowed_methods(self, path: str) -> list[str]:
        """Methods with a route matching ``path`` (``HEAD`` goes with ``GET``)."""
        methods = {r.method for r in self.routes if r.match(path) is not None}
        if "GET" in methods:
            methods.add("HEAD")
        return sorted(methods)

    def match(self, method: str, path: str) -> tuple[Handler, dict[str, str]]:
        """The handler for ``method`` and ``path`` with the matched parameters."""
        method = "GET" if method.upper() == "HEAD" else method.upper()
        for route in self.routes:
            if route.method != method:
                continue
            params = route.match(path)
            if params is not None:
                return route.handler, params
        allowed = self.allowed_methods(path)
        if allowed:
            raise HTTPError(405, f"method {method} is not allowed for {path}", details={"allowed": allowed}, headers={"Allow": ", ".join(allowed + ["OPTIONS"])})
        raise HTTPError(404, f"no route for {path}", code="not_found")

    def dispatch(self, request: Request) -> Response:
        handler, params = self.match(request.method, request.path)
        request.params = params
        return handler(request)

    def describe(self) -> list[dict[str, str]]:
        """``[{"method", "path", "name"}]`` for every route, in registration order."""
        return [{"method": r.method, "path": r.pattern, "name": r.name} for r in self.routes]
