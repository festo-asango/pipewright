"""Rendering entry points: :func:`render` to a string, :func:`write_report` to a file."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from ..core.errors import ConnectorError
from ..core.registry import RENDERERS
from .base import format_for_path, get_renderer
from .document import Report


def available_formats() -> list[str]:
    """Names of all registered renderers."""
    return RENDERERS.names()


def render(report: Report, format: str = "text", **options: Any) -> str:
    """Render ``report`` with the renderer registered as ``format`` (``text``, ``markdown``, ``html``, ``json``...)."""
    return get_renderer(format, **options).render(report)
