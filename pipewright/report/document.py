"""The report document model.

A :class:`Report` is a title, free-form metadata and an ordered list of
blocks.  Blocks are small dataclasses (:class:`Heading`, :class:`Paragraph`,
:class:`TableBlock`, :class:`KeyValue`, :class:`Chart`, :class:`CodeBlock`,
:class:`Callout`, :class:`BulletList`, :class:`Divider`) plus
:class:`Section`, which nests further blocks under a title.  Renderers walk
this tree; nothing here knows about output formats.

Reports are usually built with the fluent helpers shared by reports and
sections::

    report = Report("Nightly load", metadata={"env": "prod"})
    report.paragraph("Loaded **3** tables.")
    with report.section("Orders") as orders:
        orders.table(orders_table, max_rows=20, formats={"amount": "currency"})
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from typing import Any, ClassVar, Iterable, Iterator, Mapping, Sequence

from ..core.errors import ColumnNotFoundError, ConfigError
from ..core.schema import Schema
from ..core.table import Table
from .chartspec import ChartSpec
from .colfmt import ColumnFormat, format_value, resolve_formats
from .inline import Span, parse_inline

CALLOUT_LEVELS = ("info", "warning", "error", "success")
_CALLOUT_ALIASES = {"note": "info", "warn": "warning", "danger": "error", "ok": "success"}

BLOCK_TYPES: dict[str, type["Block"]] = {}


def _block(cls: type["Block"]) -> type["Block"]:
    BLOCK_TYPES[cls.kind] = cls
    return cls


class Block:
    """Base class of every document element."""

    kind: ClassVar[str] = "block"

    def children(self) -> list["Block"]:
        """Nested blocks (only sections have any)."""
        return []

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.kind}
        for field in dataclasses.fields(self):  # type: ignore[arg-type]
            value = getattr(self, field.name)
            if value in (None, "", [], {}) and field.name != "text":
                continue
            data[field.name] = value
        return data


@_block
@dataclasses.dataclass
class Heading(Block):
    """A stand-alone heading; ``level`` 1-6 like HTML."""

    kind: ClassVar[str] = "heading"
    text: str
    level: int = 2
    anchor: str | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.level <= 6:
            raise ConfigError("heading level must be between 1 and 6", details={"level": self.level})
