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
