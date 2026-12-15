"""HTTP API and dashboard for pipewright projects, built on :mod:`http.server`.

::

    from pipewright.server import create_app, start_in_thread

    app = create_app(settings, pipelines_dir="pipelines")
    with start_in_thread(app) as running:
        print(running.url)          # e.g. http://127.0.0.1:53817

``pipewright serve`` runs the same application from the command line.
Names are imported from their submodules on first use, so loading the
``serve`` command does not import the server itself.
"""

from __future__ import annotations

from ..core.lazy import lazy_exports

_EXPORTS = {
    "ActiveRun": "runs",
    "Api": "api",
    "App": "app",
    "AppServer": "app",
    "EventHub": "events",
    "HTTPError": "messages",
    "Request": "messages",
    "Response": "messages",
    "Route": "router",
    "Router": "router",
    "RunManager": "runs",
    "RunningServer": "app",
    "Service": "service",
    "create_app": "service",
    "format_sse": "events",
    "serve": "service",
    "start_in_thread": "app",
    "status_for": "messages",
}

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
__all__ = sorted(_EXPORTS)
