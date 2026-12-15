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
