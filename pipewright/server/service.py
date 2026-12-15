"""Assembling and serving the application.

::

    from pipewright.server import create_app, serve

    app = create_app(Settings.load("pipewright.toml"), pipelines_dir="pipelines")
    serve("127.0.0.1", 8750, app=app)      # blocks until interrupted
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

from ..core.config import Settings
from .. import __version__
from .api import Api
from .app import App, AppServer
from .dashboard import render_dashboard
from .events import EventHub
from .messages import Request, Response
from .router import Router
from .runs import RunManager

if TYPE_CHECKING:
    from ..catalog import Catalog

log = logging.getLogger("pipewright.server")


class Service(App):
    """An :class:`App` with the API, the dashboard and the resources they share."""

    def __init__(self, api: Api, *, token: str | None = None, cors_origins: Iterable[str] = (), title: str = "pipewright", owns_catalog: bool = False) -> None:
        router = api.install(Router())
        super().__init__(router, token=token, cors_origins=cors_origins)
        self.api = api
        self.title = title
        self._owns_catalog = owns_catalog
        page = render_dashboard(title=title, version=__version__)
        router.add("GET", "/", lambda request: Response.html(page), name="dashboard")

    @property
    def hub(self) -> EventHub:
        return self.api.hub

    @property
    def runs(self) -> RunManager:
        return self.api.runs

    def request(self, method: str, target: str, body: bytes = b"", headers: dict[str, str] | None = None) -> Response:
        """Handle a request without a network round trip (for scripts and tests)."""
        return self.handle(Request.from_target(method, target, headers, body))

    def close(self, timeout: float = 10.0) -> None:
        """End event streams, wait for running pipelines and close the catalog if owned."""
        self.hub.close()
        self.runs.shutdown(timeout)
        if self._owns_catalog:
            self.api.catalog.close()


def create_app(
    settings: Settings | None = None,
    *,
    catalog: "Catalog | None" = None,
    pipelines_dir: str | Path | None = None,
    jobs_path: str | Path | None = None,
    token: str | None = None,
    cors_origins: Iterable[str] = (),
    max_concurrent_runs: int = 4,
    title: str = "pipewright",
) -> Service:
    """Build the server application.

    Without ``catalog`` the one at ``settings.catalog_file`` is opened (and
    closed by :meth:`Service.close`).  ``pipelines_dir`` defaults to the
    ``pipelines_dir`` setting (``pipelines``) relative to the working
    directory; ``jobs_path`` is the scheduler's job file shown at
    ``/api/schedules``.
    """
    settings = settings or Settings.load()
    owns_catalog = catalog is None
    if catalog is None:
        from ..catalog import Catalog

        settings.home.mkdir(parents=True, exist_ok=True)
        catalog = Catalog(settings.catalog_file)
    directory = Path(pipelines_dir if pipelines_dir is not None else str(settings.extra.get("pipelines_dir", "pipelines"))).expanduser()
    hub = EventHub()
    runs = RunManager(settings, catalog, hub, max_concurrent=max_concurrent_runs)
    api = Api(settings, catalog, runs, hub, pipelines_dir=directory.resolve(), jobs_path=Path(jobs_path) if jobs_path else None)
    return Service(api, token=token, cors_origins=cors_origins, title=title, owns_catalog=owns_catalog)


def serve(
    host: str = "127.0.0.1",
    port: int = 8750,
    *,
    app: Service | None = None,
    settings: Settings | None = None,
    ready: Callable[[str], None] | None = None,
    **options: Any,
) -> None:
    """Serve ``app`` (by default ``create_app(settings, **options)``) until interrupted.

    ``ready`` is called with the server URL once the socket is listening.
    The application is closed on the way out.
    """
    app = app or create_app(settings, **options)
    try:
        server = AppServer(app, host, port)
    except BaseException:
        app.close()
        raise
    if ready is not None:
        ready(server.url)
    log.info("serving on %s", server.url)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
        app.close()
