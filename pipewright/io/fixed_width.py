"""Fixed-width text files, where every column occupies a range of characters.

Columns are described either with explicit specs (``name``/``start``/
``width``, or ``end`` instead of ``width``), with a list of widths, or, for
reading, inferred from the character positions that are blank on every
sampled line.
"""

from __future__ import annotations

import dataclasses
import itertools
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence, TextIO

from ..core.errors import ConfigError, ConnectorError
from ..core.registry import SINKS, SOURCES
from ..core.table import Table
from ..core.types import DataType
from .base import FileSink, FileSource, check_choice, check_non_negative
from .values import NullValues, TextFormat, coerce_rows, infer_text_schema, string_schema, unique_names

_ALIGNMENTS = ("left", "right", "center")


@dataclasses.dataclass(frozen=True)
class ColumnSpec:
    """One column: ``width`` characters starting at zero-based ``start``."""

    name: str
    start: int
    width: int
    align: str | None = None

    def __post_init__(self) -> None:
        if self.start < 0:
            raise ConfigError(f"column {self.name!r}: start must not be negative")
        if self.width <= 0:
            raise ConfigError(f"column {self.name!r}: width must be positive")
        if self.align is not None and self.align not in _ALIGNMENTS:
            raise ConfigError(f"column {self.name!r}: align must be one of {', '.join(_ALIGNMENTS)}")

    @property
    def end(self) -> int:
        return self.start + self.width

    def slice(self, line: str) -> str:
        return line[self.start:self.end]


def _spec_from_item(item: Any, position: int) -> ColumnSpec:
    if isinstance(item, ColumnSpec):
        return item
    if isinstance(item, str):
        parts = item.split(":")
        if len(parts) != 3:
            raise ConfigError(f"column spec {item!r} must look like 'name:start:width'")
        name, start, width = parts
        return ColumnSpec(name.strip(), int(start), int(width))
    if isinstance(item, Mapping):
        try:
            name = item["name"]
            start = int(item["start"])
        except KeyError as exc:
            raise ConfigError(f"column spec {position} is missing {exc.args[0]!r}") from None
        if "width" in item:
            width = int(item["width"])
        elif "end" in item:
            width = int(item["end"]) - start
        else:
            raise ConfigError(f"column spec {name!r} needs 'width' or 'end'")
        return ColumnSpec(str(name), start, width, item.get("align"))
    if isinstance(item, (list, tuple)) and len(item) == 3:
        return ColumnSpec(str(item[0]), int(item[1]), int(item[2]))
    raise ConfigError(f"invalid column spec {item!r}")
