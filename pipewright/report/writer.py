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


def write_report(
    report: Report,
    path: str | os.PathLike[str],
    format: str | None = None,
    *,
    encoding: str = "utf-8",
    make_dirs: bool = True,
    **options: Any,
) -> Path:
    """Render ``report`` and write it to ``path``.

    The format defaults to the one matching the file extension (``.md``,
    ``.html``, ``.json``, ``.txt``...).  The file is written to a temporary
    sibling first and moved into place, so readers never see a partial
    report.  Returns the resolved path.
    """
    target = Path(path).expanduser()
    fmt = format or format_for_path(target)
    text = render(report, fmt, **options)
    if make_dirs:
        target.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            with os.fdopen(handle, "w", encoding=encoding, newline="\n") as stream:
                stream.write(text)
            os.replace(temp_name, target)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ConnectorError(f"cannot write report to {str(target)!r}: {exc.strerror or exc}", details={"path": str(target), "format": fmt}) from exc
    return target.resolve()
