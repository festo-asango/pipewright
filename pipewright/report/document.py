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


@_block
@dataclasses.dataclass
class Paragraph(Block):
    """Running text with inline markup (see :mod:`pipewright.report.inline`)."""

    kind: ClassVar[str] = "paragraph"
    text: str

    @property
    def spans(self) -> list[Span]:
        return parse_inline(self.text)


@_block
@dataclasses.dataclass
class BulletList(Block):
    """A bulleted (or numbered) list of inline-markup items."""

    kind: ClassVar[str] = "list"
    items: list[str]
    ordered: bool = False

    def __post_init__(self) -> None:
        self.items = [str(item) for item in self.items]


@_block
@dataclasses.dataclass
class TableBlock(Block):
    """A :class:`~pipewright.core.table.Table` with display options.

    ``columns`` selects and orders the visible columns, ``formats`` maps
    column names to anything :meth:`ColumnFormat.coerce` accepts and
    ``max_rows`` truncates long tables (renderers note the hidden rows).
    """

    kind: ClassVar[str] = "table"
    table: Table
    title: str = ""
    formats: dict[str, Any] = dataclasses.field(default_factory=dict)
    max_rows: int | None = None
    columns: list[str] | None = None
    caption: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.table, Table):
            raise ConfigError(f"TableBlock needs a Table, got {type(self.table).__name__}")
        if self.max_rows is not None and self.max_rows < 0:
            raise ConfigError("max_rows must not be negative", details={"max_rows": self.max_rows})
        if self.columns is not None:
            self.columns = list(self.columns)
            self.table.schema.require(self.columns)
        for name in self.formats:
            if name not in self.table.schema:
                raise ColumnNotFoundError(name, self.table.columns)

    def visible_table(self) -> Table:
        """The selected columns and at most ``max_rows`` rows."""
        table = self.table
        if self.columns is not None:
            table = table.select(self.columns)
        if self.max_rows is not None:
            table = table.head(self.max_rows)
        return table

    @property
    def hidden_rows(self) -> int:
        """Rows cut off by ``max_rows``."""
        if self.max_rows is None:
            return 0
        return max(0, self.table.num_rows - self.max_rows)

    def column_formats(self) -> dict[str, ColumnFormat]:
        """Resolved formats for the visible columns."""
        visible = self.visible_table()
        overrides = {k: v for k, v in self.formats.items() if k in visible.schema}
        return resolve_formats(visible.schema, overrides, visible.rows)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "type": self.kind,
            "schema": self.table.schema.to_dict(),
            "rows": self.table.to_dicts(),
        }
        for name in ("title", "caption", "max_rows", "columns"):
            value = getattr(self, name)
            if value not in (None, ""):
                data[name] = value
        specs = {k: v for k, v in self.formats.items() if isinstance(v, (str, Mapping))}
        if specs:
            data["formats"] = specs
        return data


@_block
@dataclasses.dataclass
class KeyValue(Block):
    """A list of labelled values (run metadata, totals...)."""

    kind: ClassVar[str] = "key_value"
    items: list[tuple[str, Any]]
    title: str = ""
    formats: dict[str, Any] = dataclasses.field(default_factory=dict)

    def __post_init__(self) -> None:
        source = self.items.items() if isinstance(self.items, Mapping) else self.items
        pairs = []
        for entry in source:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise ConfigError(f"key/value items must be pairs, got {entry!r}")
            pairs.append((str(entry[0]), entry[1]))
        self.items = pairs

    def formatted(self) -> list[tuple[str, str]]:
        """Items with values rendered through their formats."""
        out = []
        for key, value in self.items:
            spec = self.formats.get(key)
            text = ColumnFormat.coerce(spec).format(value) if spec is not None else format_value(value)
            out.append((key, text))
        return out

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.kind, "items": [list(pair) for pair in self.items]}
        if self.title:
            data["title"] = self.title
        specs = {k: v for k, v in self.formats.items() if isinstance(v, (str, Mapping))}
        if specs:
            data["formats"] = specs
        return data


@_block
@dataclasses.dataclass
class Chart(Block):
    """A chart described by a :class:`~pipewright.report.chartspec.ChartSpec`."""

    kind: ClassVar[str] = "chart"
    spec: ChartSpec
    caption: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.spec, Mapping):
            self.spec = ChartSpec.from_dict(self.spec)
        if not isinstance(self.spec, ChartSpec):
            raise ConfigError(f"Chart needs a ChartSpec, got {type(self.spec).__name__}")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.kind, "spec": self.spec.to_dict()}
        if self.caption:
            data["caption"] = self.caption
        return data


@_block
@dataclasses.dataclass
class CodeBlock(Block):
    """Pre-formatted text, optionally tagged with a language for highlighting."""

    kind: ClassVar[str] = "code"
    code: str
    language: str = ""
    title: str = ""


@_block
@dataclasses.dataclass
class Callout(Block):
    """A highlighted note; ``level`` is info, warning, error or success."""

    kind: ClassVar[str] = "callout"
    text: str
    level: str = "info"
    title: str = ""

    def __post_init__(self) -> None:
        level = _CALLOUT_ALIASES.get(self.level.lower(), self.level.lower())
        if level not in CALLOUT_LEVELS:
            raise ConfigError(f"unknown callout level {self.level!r}", details={"available": list(CALLOUT_LEVELS)})
        self.level = level

    @property
    def label(self) -> str:
        """Title, or the capitalised level when no title is set."""
        return self.title or self.level.capitalize()


@_block
@dataclasses.dataclass
class Divider(Block):
    """A horizontal rule."""

    kind: ClassVar[str] = "divider"


class BlockContainer:
    """Fluent builder methods shared by :class:`Report` and :class:`Section`."""

    blocks: list[Block]

    def add(self, *blocks: Block) -> "BlockContainer":
        """Append blocks; returns ``self`` for chaining."""
        for block in blocks:
            if not isinstance(block, Block):
                raise ConfigError(f"cannot add {type(block).__name__} to a report; expected a Block")
            self.blocks.append(block)
        return self

    def _append(self, block: Any) -> Any:
        self.blocks.append(block)
        return block

    def heading(self, text: str, level: int = 2, *, anchor: str | None = None) -> Heading:
        return self._append(Heading(text, level, anchor))

    def paragraph(self, text: str) -> Paragraph:
        return self._append(Paragraph(text))

    def bullets(self, items: Iterable[Any], *, ordered: bool = False) -> BulletList:
        return self._append(BulletList([str(i) for i in items], ordered))

    def table(self, table: Table, **options: Any) -> TableBlock:
        return self._append(TableBlock(table, **options))

    def key_values(self, items: Mapping[str, Any] | Sequence[tuple[str, Any]], **options: Any) -> KeyValue:
        return self._append(KeyValue(items, **options))  # type: ignore[arg-type]

    def chart(self, spec: ChartSpec, caption: str = "") -> Chart:
        return self._append(Chart(spec, caption))

    def code(self, code: str, language: str = "", *, title: str = "") -> CodeBlock:
        return self._append(CodeBlock(code, language, title))

    def callout(self, text: str, level: str = "info", *, title: str = "") -> Callout:
        return self._append(Callout(text, level, title))

    def note(self, text: str, *, title: str = "") -> Callout:
        return self.callout(text, "info", title=title)

    def warning(self, text: str, *, title: str = "") -> Callout:
        return self.callout(text, "warning", title=title)

    def error(self, text: str, *, title: str = "") -> Callout:
        return self.callout(text, "error", title=title)

    def divider(self) -> Divider:
        return self._append(Divider())

    def section(self, title: str, *, anchor: str | None = None) -> "Section":
        """Append and return a nested section (usable as a context manager)."""
        return self._append(Section(title, anchor=anchor))

    def walk(self, depth: int = 0) -> Iterator[tuple[int, Block]]:
        """Depth-first ``(depth, block)`` pairs; section contents are one level deeper."""
        for block in self.blocks:
            yield depth, block
            if isinstance(block, Section):
                yield from block.walk(depth + 1)

    def find(self, kind: type[Block] | str) -> list[Block]:
        """All blocks (at any depth) of a given class or kind name."""
        if isinstance(kind, str):
            return [b for _, b in self.walk() if b.kind == kind]
        return [b for _, b in self.walk() if isinstance(b, kind)]


@_block
@dataclasses.dataclass
class Section(Block, BlockContainer):
    """A titled group of blocks; sections nest to any depth."""

    kind: ClassVar[str] = "section"
    title: str
    blocks: list[Block] = dataclasses.field(default_factory=list)
    anchor: str | None = None

    def children(self) -> list[Block]:
        return list(self.blocks)

    def __enter__(self) -> "Section":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.kind, "title": self.title, "blocks": [b.to_dict() for b in self.blocks]}
        if self.anchor:
            data["anchor"] = self.anchor
        return data


@dataclasses.dataclass(frozen=True)
class OutlineEntry:
    """One line of a table of contents."""

    level: int
    title: str
    anchor: str
    block: Block


def slugify(text: str) -> str:
    """GitHub-style anchor: lower case, punctuation removed, spaces to hyphens."""
    normalized = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()
    stripped = re.sub(r"[^\w\s-]", "", stripped)
    return re.sub(r"\s+", "-", stripped.strip()) or "section"


def section_level(depth: int) -> int:
    """Heading level of a section at ``depth`` (the report title is level 1)."""
    return min(depth + 2, 6)


@dataclasses.dataclass
class Report(BlockContainer):
    """A titled document made of blocks."""

    title: str
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)
    blocks: list[Block] = dataclasses.field(default_factory=list)
    subtitle: str = ""

    def outline(self) -> list[OutlineEntry]:
        """Sections and headings in document order with unique anchors.

        Explicit anchors are kept (and reserved first); generated ones are
        de-duplicated with ``-1``, ``-2``... suffixes.
        """
        taken: set[str] = {b.anchor for _, b in self.walk() if isinstance(b, (Section, Heading)) and b.anchor}
        entries = []
        for depth, block in self.walk():
            if isinstance(block, Section):
                level, title = section_level(depth), block.title
            elif isinstance(block, Heading):
                level, title = block.level, block.text
            else:
                continue
            anchor = block.anchor
            if not anchor:
                base = slugify(title)
                anchor, counter = base, 0
                while anchor in taken:
                    counter += 1
                    anchor = f"{base}-{counter}"
                taken.add(anchor)
            entries.append(OutlineEntry(level, title, anchor, block))
        return entries

    def anchors(self) -> dict[int, str]:
        """Anchor per section/heading keyed by ``id(block)``."""
        return {id(entry.block): entry.anchor for entry in self.outline()}

    def as_section(self) -> Section:
        """This report's blocks wrapped in a section titled like the report."""
        return Section(self.title, list(self.blocks))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"title": self.title}
        if self.subtitle:
            data["subtitle"] = self.subtitle
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        data["blocks"] = [block.to_dict() for block in self.blocks]
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Report":
        """Rebuild a report from :meth:`to_dict` output (e.g. parsed JSON)."""
        if "title" not in data:
            raise ConfigError("report definition needs a 'title'")
        return cls(
            str(data["title"]),
            dict(data.get("metadata", {})),
            [block_from_dict(b) for b in data.get("blocks", [])],
            str(data.get("subtitle", "")),
        )


def block_from_dict(data: Mapping[str, Any]) -> Block:
    """Inverse of :meth:`Block.to_dict`."""
    options = dict(data)
    kind = options.pop("type", None)
    cls = BLOCK_TYPES.get(str(kind))
    if cls is None:
        raise ConfigError(f"unknown block type {kind!r}", details={"available": sorted(BLOCK_TYPES)})
    if cls is TableBlock:
        schema = Schema.from_dict(options.pop("schema", {"fields": []}))
        rows = options.pop("rows", [])
        for derived in ("row_count", "display"):  # added by the JSON renderer
            options.pop(derived, None)
        options["table"] = Table.from_rows(rows, schema, coerce=True)
    elif cls is Section:
        options["blocks"] = [block_from_dict(b) for b in options.get("blocks", [])]
    elif cls is KeyValue:
        options["items"] = [tuple(pair) for pair in options.get("items", [])]
    try:
        return cls(**options)
    except TypeError as exc:
        raise ConfigError(f"invalid {kind} block: {exc}") from exc
