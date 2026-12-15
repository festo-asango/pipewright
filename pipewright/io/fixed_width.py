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


def parse_specs(
    columns: Sequence[Any] | None = None,
    widths: Sequence[int] | None = None,
    names: Sequence[str] | None = None,
) -> list[ColumnSpec] | None:
    """Build column specs from ``columns`` or from consecutive ``widths``.

    Returns ``None`` when neither is given (specs will be inferred).  Raises
    :class:`ConfigError` for overlapping columns or duplicate names.
    """
    if columns is not None and widths is not None:
        raise ConfigError("give either 'columns' or 'widths', not both")
    if widths is not None:
        if names is not None and len(names) != len(widths):
            raise ConfigError(f"{len(names)} names given for {len(widths)} widths")
        specs, start = [], 0
        for index, width in enumerate(widths):
            name = names[index] if names is not None else f"column_{index + 1}"
            specs.append(ColumnSpec(name, start, int(width)))
            start += int(width)
    elif columns is not None:
        specs = [_spec_from_item(item, index) for index, item in enumerate(columns)]
    else:
        return None
    seen: set[str] = set()
    for spec in specs:
        if spec.name in seen:
            raise ConfigError(f"duplicate fixed-width column {spec.name!r}")
        seen.add(spec.name)
    ordered = sorted(specs, key=lambda s: s.start)
    for left, right in zip(ordered, ordered[1:]):
        if right.start < left.end:
            raise ConfigError(f"fixed-width columns {left.name!r} and {right.name!r} overlap")
    return specs


def infer_specs(lines: Sequence[str], names: Sequence[str] | None = None) -> list[ColumnSpec]:
    """Infer column boundaries from character positions blank on every line.

    A run of non-blank positions forms a column; each column extends to the
    start of the next so that values may grow into the separating spaces.
    """
    sample = [line.rstrip("\r\n") for line in lines if line.strip()]
    if not sample:
        return []
    width = max(len(line) for line in sample)
    occupied = [False] * width
    for line in sample:
        for index, char in enumerate(line):
            if not char.isspace():
                occupied[index] = True
    ranges: list[tuple[int, int]] = []
    start: int | None = None
    for index, used in enumerate(occupied + [False]):
        if used and start is None:
            start = index
        elif not used and start is not None:
            ranges.append((start, index))
            start = None
    specs = []
    for position, (begin, _end) in enumerate(ranges):
        stop = ranges[position + 1][0] if position + 1 < len(ranges) else width
        name = names[position] if names is not None and position < len(names) else f"column_{position + 1}"
        specs.append(ColumnSpec(name, begin, stop - begin))
    return specs
