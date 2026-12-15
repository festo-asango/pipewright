"""Renderer base class and registry helpers.

A renderer turns a :class:`~pipewright.report.document.Report` into a
string.  Subclasses implement one ``render_<kind>`` method per block kind
(``render_paragraph``, ``render_table``...) plus :meth:`Renderer.render_title`
and :meth:`Renderer.join`; the base class walks the document and dispatches.

Renderers are registered in :data:`pipewright.core.registry.RENDERERS`
under their format name and constructed with keyword options, so they can
be configured from plain dictionaries via ``from_options``.
"""

from __future__ import annotations

from pathlib import PurePath
from typing import Any, ClassVar

from ..core.errors import ConfigError
from ..core.interfaces import Configurable
from ..core.registry import RENDERERS
from .document import Block, Report, Section


class Renderer(Configurable):
    """Base class of every output format."""

    name: ClassVar[str] = ""
    #: File extensions (with dot) that select this renderer in ``write_report``.
    extensions: ClassVar[tuple[str, ...]] = ()
    media_type: ClassVar[str] = "text/plain"

    def __init__(self) -> None:
        self._anchors: dict[int, str] = {}
        self._report: Report | None = None

    def render(self, report: Report) -> str:
        """Render a whole report.

        A renderer instance keeps per-document state (anchors) while
        rendering, so share instances between threads only if they render
        sequentially.
        """
        if not isinstance(report, Report):
            raise ConfigError(f"{self.name} renderer expects a Report, got {type(report).__name__}")
        self._report = report
        self._anchors = report.anchors()
        try:
            parts = [self.render_title(report)]
            parts.extend(self.render_blocks(report.blocks, 0))
            return self.join([p for p in parts if p], top_level=True)
        finally:
            self._report = None

    def render_blocks(self, blocks: list[Block], depth: int) -> list[str]:
        """Render each block, dropping empty results."""
        rendered = (self.render_block(block, depth) for block in blocks)
        return [text for text in rendered if text]

    def render_block(self, block: Block, depth: int) -> str:
        """Dispatch to ``render_<kind>``."""
        method = getattr(self, f"render_{block.kind}", None)
        if method is None:
            raise ConfigError(f"the {self.name} renderer cannot render {block.kind!r} blocks")
        return method(block, depth)

    def anchor(self, block: Block) -> str:
        """Unique anchor of a section or heading in the current document."""
        return self._anchors.get(id(block), "")

    def render_section(self, block: Section, depth: int) -> str:
        """Default section rendering: a heading followed by the nested blocks."""
        parts = [self.section_heading(block, depth)]
        parts.extend(self.render_blocks(block.blocks, depth + 1))
        return self.join(parts, top_level=False)

    def render_title(self, report: Report) -> str:
        """Document title, subtitle and metadata (subclasses add their markup)."""
        return report.title

    def section_heading(self, section: Section, depth: int) -> str:
        """Heading line(s) introducing a section at ``depth``."""
        return section.title

    def join(self, parts: list[str], *, top_level: bool) -> str:
        """Combine rendered blocks; the default separates them with blank lines."""
        text = "\n\n".join(parts)
        return text + "\n" if top_level else text


def get_renderer(fmt: str, **options: Any) -> Renderer:
    """Instantiate the renderer registered for ``fmt`` with ``options``."""
    cls = RENDERERS.get(fmt)
    renderer = cls.from_options(options)
    assert isinstance(renderer, Renderer)
    return renderer


def format_for_path(path: str | PurePath) -> str:
    """Renderer name chosen by a file's extension (``.md`` -> ``markdown``)."""
    suffixes = [s.lower() for s in PurePath(path).suffixes]
    candidates = ["".join(suffixes[i:]) for i in range(len(suffixes))]
    for name, cls in RENDERERS.items():
        exts = getattr(cls, "extensions", ())
        if any(c in exts for c in candidates):
            return name
    known = sorted({ext for _, cls in RENDERERS.items() for ext in getattr(cls, "extensions", ())})
    raise ConfigError(
        f"cannot choose a report format for {str(path)!r} from its extension",
        details={"known_extensions": known},
    )
