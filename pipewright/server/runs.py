"""Pipeline runs started through the API, executed in background threads.

Each run gets its run id before its thread starts, so ``POST
/api/pipelines/{name}/runs`` can answer immediately.  Runs are recorded in
the catalog by a :class:`~pipewright.catalog.CatalogRecorder` and their
events are forwarded to the :class:`~.events.EventHub` for SSE clients.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from ..core.context import RunContext
from ..core.errors import ConfigError
from ..core.events import Event
from ..core.config import Settings

if TYPE_CHECKING:
    from ..catalog import Catalog
    from .events import EventHub

log = logging.getLogger("pipewright.server")
EXECUTORS = ("sequential", "threaded")
