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


@SOURCES.register(aliases=("fwf", "fixed"))
class FixedWidthSource(FileSource):
    """Read fixed-width text.

    ``columns`` (specs) or ``widths`` (+ ``names``) describe the layout;
    without them it is inferred from the first ``infer_sample`` lines.
    ``header`` reads names from the first line using the layout.  ``trim``
    strips padding; ``null_values``, ``schema``, ``types``, ``infer_types``,
    ``skip_rows``, ``comment`` and ``on_type_error`` behave as for CSV.
    ``long_lines="error"`` rejects lines with content beyond the last column.
    """

    name = "fixed_width"

    def __init__(
        self,
        path: Any,
        *,
        columns: Sequence[Any] | None = None,
        widths: Sequence[int] | None = None,
        names: Sequence[str] | None = None,
        header: bool = False,
        trim: bool = True,
        null_values: Sequence[str] | str | None = ("",),
        types: Mapping[str, str] | None = None,
        infer_types: bool = True,
        infer_sample: int | None = 1000,
        skip_rows: int = 0,
        comment: str | None = None,
        long_lines: str = "ignore",
        on_type_error: str = "raise",
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.specs = parse_specs(columns, widths, names)
        self.names = list(names) if names is not None else None
        self.header = bool(header)
        self.trim = bool(trim)
        self.null_values = NullValues(null_values)
        self.types = {name: DataType.parse(t) for name, t in (types or {}).items()}
        self.infer_types = bool(infer_types)
        self.infer_sample = check_non_negative("infer_sample", infer_sample)
        self.skip_rows = check_non_negative("skip_rows", skip_rows, allow_none=False) or 0
        self.comment = comment
        self.long_lines = check_choice("long_lines", long_lines, ("ignore", "error"))
        self.on_type_error = check_choice("on_type_error", on_type_error, ("raise", "null"))

    def _lines(self, stream: TextIO) -> list[tuple[int, str]]:
        numbered = []
        for number, line in enumerate(itertools.islice(stream, self.skip_rows, None), start=self.skip_rows + 1):
            text = line.rstrip("\r\n")
            if not text.strip() or (self.comment and text.lstrip().startswith(self.comment)):
                continue
            numbered.append((number, text))
        return numbered

    def read_stream(self, stream: TextIO, label: str) -> Table:
        """Parse fixed-width text from ``stream``."""
        lines = self._lines(stream)
        specs = self.specs
        if specs is None:
            sample = [text for _, text in lines[: self.infer_sample or len(lines)]]
            specs = infer_specs(sample, None if self.header else self.names)
        if self.header and lines:
            _, header_line = lines.pop(0)
            if self.names is None:
                labels = unique_names(spec.slice(header_line).strip() for spec in specs)
                specs = [dataclasses.replace(spec, name=name) for spec, name in zip(specs, labels)]
        last_end = max((spec.end for spec in specs), default=0)
        rows = []
        for number, text in lines:
            if self.long_lines == "error" and text[last_end:].strip():
                raise ConnectorError(
                    f"{label}, line {number}: content beyond column {last_end}: {text[last_end:].strip()!r}",
                    details={"source": label, "line": number},
                )
            row = {}
            for spec in specs:
                value = spec.slice(text)
                if self.trim:
                    value = value.strip()
                row[spec.name] = None if value in self.null_values else value
            rows.append(row)
        columns = [spec.name for spec in specs]
        explicit = self.schema_for(None)
        if explicit is not None:
            schema = explicit
        elif self.infer_types:
            schema = infer_text_schema(rows, columns, sample=self.infer_sample, overrides=self.types)
        else:
            schema = string_schema(columns)
        typed = coerce_rows(rows, schema, source=label, on_error=self.on_type_error, line_numbers=[n for n, _ in lines])
        return Table(schema, list(typed), validate=False)

    def read_file(self, path: Path, ctx: Any = None) -> Table:
        with self.open_text(path, newline=None) as stream:
            table = self.read_stream(stream, str(path))
        explicit = self.schema_for(path, ctx)
        if explicit is not None and table.schema != explicit:
            return table.with_schema(explicit)
        return table


def _align(text: str, width: int, align: str, fill: str) -> str:
    if align == "right":
        return text.rjust(width, fill)
    if align == "center":
        return text.center(width, fill)
    return text.ljust(width, fill)


@SINKS.register(aliases=("fwf", "fixed"))
class FixedWidthSink(FileSink):
    """Write fixed-width text.

    Without ``columns``/``widths`` each column is as wide as its longest
    value or header.  ``align`` is ``auto`` (numbers right, text left), a
    single alignment, or a mapping per column.  ``separator`` is inserted
    between columns; ``overflow`` decides whether too-long values are
    ``truncate``-d or raise (``error``).  Value rendering follows ``null``,
    ``float_format`` and the date format options.
    """

    name = "fixed_width"
    newline = None

    def __init__(
        self,
        path: Any,
        *,
        columns: Sequence[Any] | None = None,
        widths: Sequence[int] | None = None,
        header: bool = True,
        align: str | Mapping[str, str] = "auto",
        fill: str = " ",
        separator: str = "",
        overflow: str = "error",
        null: str = "",
        float_format: str | None = None,
        date_format: str | None = None,
        datetime_format: str | None = None,
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        if columns is not None and widths is not None:
            raise ConfigError("give either 'columns' or 'widths', not both")
        self.column_specs = columns
        self.widths = list(widths) if widths is not None else None
        self.header = bool(header)
        if isinstance(align, str) and align not in (*_ALIGNMENTS, "auto"):
            raise ConfigError(f"invalid align {align!r}")
        self.align = align
        if len(fill) != 1:
            raise ConfigError("fill must be a single character")
        self.fill = fill
        self.separator = separator
        self.overflow = check_choice("overflow", overflow, ("error", "truncate"))
        self.text_format = TextFormat(null=null, float_format=float_format, date_format=date_format, datetime_format=datetime_format)

    def layout(self, table: Table, cells: list[list[str]]) -> list[ColumnSpec]:
        """Column specs for ``table`` (explicit, from widths, or measured)."""
        if self.column_specs is not None:
            specs = parse_specs(self.column_specs) or []
            missing = [spec.name for spec in specs if spec.name not in table.schema]
            if missing:
                raise ConnectorError(f"fixed-width layout names unknown columns: {', '.join(missing)}")
            return specs
        names = table.columns
        if self.widths is not None:
            if len(self.widths) != len(names):
                raise ConfigError(f"{len(self.widths)} widths given for {len(names)} columns")
            measured = self.widths
        else:
            measured = [
                max([len(name) if self.header else 1] + [len(row[index]) for row in cells])
                for index, name in enumerate(names)
            ]
        specs, start = [], 0
        for name, width in zip(names, measured):
            specs.append(ColumnSpec(name, start, width))
            start += width + len(self.separator)
        return specs

    def _alignment(self, spec: ColumnSpec, dtype: DataType) -> str:
        if spec.align:
            return spec.align
        if isinstance(self.align, Mapping):
            return self.align.get(spec.name, "right" if dtype.is_numeric else "left")
        if self.align == "auto":
            return "right" if dtype.is_numeric else "left"
        return self.align

    def _render(self, values: Iterable[tuple[ColumnSpec, str, str]]) -> str:
        line = ""
        for spec, text, align in values:
            if len(text) > spec.width:
                if self.overflow == "error":
                    raise ConnectorError(
                        f"value {text!r} is wider than column {spec.name!r} ({spec.width}); set overflow='truncate'",
                        details={"column": spec.name, "width": spec.width},
                    )
                text = text[: spec.width]
            if len(line) < spec.start:
                line = line.ljust(spec.start, self.fill) if self.column_specs is not None else line + self.separator
            line += _align(text, spec.width, align, self.fill)
        return line.rstrip() if self.fill == " " else line

    def write_stream(self, stream: TextIO, table: Table, *, appending: bool) -> None:
        names = table.columns
        cells = [[self.text_format.format(row[name]) for name in names] for row in table.rows]
        specs = self.layout(table, cells)
        index = {name: position for position, name in enumerate(names)}
        aligns = [self._alignment(spec, table.schema.field(spec.name).dtype) for spec in specs]
        if self.header and not appending:
            stream.write(self._render((spec, spec.name, "left") for spec in specs) + "\n")
        for row in cells:
            stream.write(self._render((spec, row[index[spec.name]], align) for spec, align in zip(specs, aligns)) + "\n")
