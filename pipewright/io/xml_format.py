"""XML documents with one element per record.

The source finds record elements with ``record_path`` (an ElementTree path
such as ``book`` or ``catalog/book``; by default every child of the root is
a record).  Attributes and child elements become columns; nested elements
are flattened into dotted names and repeated elements become lists.  Simple
record tags are read incrementally with :func:`xml.etree.ElementTree.iterparse`
so large documents are not held in memory as a tree.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterator, Mapping, TextIO

from ..core.errors import ConfigError, ConnectorError
from ..core.registry import SINKS, SOURCES
from ..core.schema import Schema
from ..core.table import Table
from .base import FileSink, FileSource, check_choice
from .flatten import flatten_record, unflatten_record
from .values import NullValues, TextFormat, coerce_rows, infer_text_column

_SIMPLE_TAG_RE = re.compile(r"^[A-Za-z_][\w.\-]*$")
_INVALID_TAG_CHARS = re.compile(r"[^\w.\-]")
_XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
_XSI_NIL = f"{{{_XSI_NS}}}nil"


def local_name(tag: str) -> str:
    """Tag without its ``{namespace}`` prefix."""
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag


def element_to_record(
    element: ET.Element,
    *,
    attributes: bool = True,
    attribute_prefix: str = "",
    text_key: str = "value",
    strip_namespaces: bool = True,
) -> dict[str, Any]:
    """Convert an element to a nested dictionary.

    Attributes become keys (with ``attribute_prefix``), child elements become
    keys holding their text (or a nested dictionary when they have children
    or attributes of their own), repeated children become lists, and text
    mixed with children is stored under ``text_key``.
    """

    def name_of(tag: str) -> str:
        return local_name(tag) if strip_namespaces else tag

    def convert(node: ET.Element) -> Any:
        if node.get(_XSI_NIL, "").strip().lower() in ("true", "1"):
            return None
        result: dict[str, Any] = {}
        if attributes:
            for key, value in node.attrib.items():
                result[attribute_prefix + name_of(key)] = value
        for child in node:
            if not isinstance(child.tag, str):
                continue  # comments and processing instructions
            key = name_of(child.tag)
            value = convert(child)
            if key in result:
                existing = result[key]
                if isinstance(existing, list):
                    existing.append(value)
                else:
                    result[key] = [existing, value]
            else:
                result[key] = value
        text = (node.text or "").strip()
        if not result:
            return text if text else None
        if text:
            result[text_key] = text
        return result

    converted = convert(element)
    if isinstance(converted, dict):
        return converted
    return {text_key: converted}


@SOURCES.register()
class XmlSource(FileSource):
    """Read records from an XML document.

    ``record_path`` selects record elements (default: children of the root).
    ``attributes`` includes attributes (prefixed with ``attribute_prefix``);
    ``text_key`` names element text that sits next to child elements.
    ``flatten`` turns nested elements into ``parent.child`` columns (``sep``)
    and ``strip_namespaces`` drops ``{uri}`` prefixes.  Values are strings,
    typed by ``schema`` or inference (``infer_types``) after mapping
    ``null_values`` to null.
    """

    name = "xml"

    def __init__(
        self,
        path: Any,
        *,
        record_path: str | None = None,
        attributes: bool = True,
        attribute_prefix: str = "",
        text_key: str = "value",
        flatten: bool = True,
        sep: str = ".",
        strip_namespaces: bool = True,
        infer_types: bool = True,
        null_values: Any = ("",),
        on_type_error: str = "raise",
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.record_path = record_path.strip() if record_path else None
        self.attributes = bool(attributes)
        self.attribute_prefix = attribute_prefix
        self.text_key = text_key
        self.flatten = bool(flatten)
        self.sep = sep
        self.strip_namespaces = bool(strip_namespaces)
        self.infer_types = bool(infer_types)
        self.null_values = NullValues(null_values)
        self.on_type_error = check_choice("on_type_error", on_type_error, ("raise", "null"))

    def _record(self, element: ET.Element) -> dict[str, Any]:
        record = element_to_record(
            element,
            attributes=self.attributes,
            attribute_prefix=self.attribute_prefix,
            text_key=self.text_key,
            strip_namespaces=self.strip_namespaces,
        )
        if self.flatten:
            record = flatten_record(record, sep=self.sep)
        return {key: self.null_values.convert(value) for key, value in record.items()}

    def _iter_streaming(self, stream: TextIO, tag: str) -> Iterator[ET.Element]:
        """Yield outermost ``tag`` elements below the root as soon as they are complete.

        Each yielded element is detached from its parent afterwards so memory
        use stays proportional to one record.
        """
        stack: list[ET.Element] = []
        nested = 0
        for event, element in ET.iterparse(stream, events=("start", "end")):
            if event == "start":
                stack.append(element)
                if len(stack) > 1 and local_name(element.tag) == tag:
                    nested += 1
                continue
            stack.pop()
            if not stack or local_name(element.tag) != tag:
                continue
            nested -= 1
            if nested == 0:
                yield element
                stack[-1].remove(element)

    def _elements(self, stream: TextIO) -> Iterator[ET.Element]:
        path = self.record_path
        if path is None:
            root = ET.parse(stream).getroot()
            yield from (child for child in root if isinstance(child.tag, str))
            return
        if _SIMPLE_TAG_RE.match(path):
            yield from self._iter_streaming(stream, path)
            return
        root = ET.parse(stream).getroot()
        parts = path.split("/")
        if parts and parts[0] and local_name(root.tag) == parts[0] and not path.startswith("."):
            path = "/".join(parts[1:]) or "."
        yield from root.iterfind(path)

    def records(self, stream: TextIO, label: str) -> list[dict[str, Any]]:
        """Parse record dictionaries (string values) from an XML stream."""
        try:
            return [self._record(element) for element in self._elements(stream)]
        except ET.ParseError as exc:
            line, column = exc.position
            raise ConnectorError(
                f"invalid XML in {label} at line {line}, column {column}: {exc}",
                details={"source": label, "line": line, "column": column},
            ) from exc
        except SyntaxError as exc:
            raise ConfigError(f"invalid record_path {self.record_path!r}: {exc}") from exc

    def read_file(self, path: Path, ctx: Any = None) -> Table:
        label = str(path)
        with self.open_text(path, newline=None) as stream:
            rows = self.records(stream, label)
        explicit = self.schema_for(path, ctx)
        if explicit is not None:
            return Table(explicit, list(coerce_rows(rows, explicit, source=label, on_error=self.on_type_error)), validate=False)
        inferred = Schema.infer(rows, sample=None)
        if not self.infer_types:
            return Table(inferred, rows)
        fields = []
        for field in inferred:
            values = [row.get(field.name) for row in rows]
            if all(value is None or isinstance(value, str) for value in values):
                fields.append(field.with_type(infer_text_column(values)))
            else:
                fields.append(field)
        schema = Schema(fields)
        return Table(schema, list(coerce_rows(rows, schema, source=label, on_error=self.on_type_error)), validate=False)


def safe_tag(name: str) -> str:
    """Turn a column name into a valid XML element name."""
    tag = _INVALID_TAG_CHARS.sub("_", name.strip()) or "field"
    if not (tag[0].isalpha() or tag[0] == "_") or tag.lower().startswith("xml"):
        tag = "_" + tag
    return tag


@SINKS.register()
class XmlSink(FileSink):
    """Write records as XML elements.

    ``root_tag`` wraps ``record_tag`` elements.  Columns listed in
    ``attributes`` become attributes of the record element; the rest become
    child elements, with dotted names nested when ``unflatten`` is set and
    lists written as repeated elements.  ``nulls`` is ``omit`` (leave the
    element out), ``empty`` (empty element) or ``nil`` (``xsi:nil="true"``).
    ``pretty`` indents the output.  Appending re-reads the existing records
    and rewrites the document.
    """

    name = "xml"
    streaming_append = False
    newline = None

    def __init__(
        self,
        path: Any,
        *,
        root_tag: str = "records",
        record_tag: str = "record",
        attributes: list[str] | None = None,
        unflatten: bool = True,
        sep: str = ".",
        nulls: str = "omit",
        pretty: bool = True,
        indent: str = "  ",
        xml_declaration: bool = True,
        true: str = "true",
        false: str = "false",
        **options: Any,
    ) -> None:
        super().__init__(path, **options)
        self.root_tag = safe_tag(root_tag)
        self.record_tag = safe_tag(record_tag)
        self.attribute_columns = list(attributes or [])
        self.unflatten = bool(unflatten)
        self.sep = sep
        self.nulls = check_choice("nulls", nulls, ("omit", "empty", "nil"))
        self.pretty = bool(pretty)
        self.indent = indent
        self.xml_declaration = bool(xml_declaration)
        self.text_format = TextFormat(true=true, false=false)

    def _append_value(self, parent: ET.Element, name: str, value: Any) -> None:
        tag = safe_tag(name)
        if value is None:
            if self.nulls == "omit":
                return
            child = ET.SubElement(parent, tag)
            if self.nulls == "nil":
                child.set("xsi:nil", "true")
            return
        if isinstance(value, list):
            for item in value:
                self._append_value(parent, name, item)
            return
        child = ET.SubElement(parent, tag)
        if isinstance(value, Mapping):
            for key, item in value.items():
                self._append_value(child, str(key), item)
        else:
            child.text = self.text_format.format(value)

    def build(self, table: Table) -> ET.Element:
        """Element tree for ``table``."""
        missing = [c for c in self.attribute_columns if c not in table.schema]
        if missing:
            raise ConnectorError(f"attribute columns not in table: {', '.join(missing)}")
        root = ET.Element(self.root_tag)
        if self.nulls == "nil":
            root.set("xmlns:xsi", _XSI_NS)
        for row in table.rows:
            record = ET.SubElement(root, self.record_tag)
            for column in self.attribute_columns:
                if row[column] is not None:
                    record.set(safe_tag(column), self.text_format.format(row[column]))
            body = {k: v for k, v in row.items() if k not in self.attribute_columns}
            if self.unflatten:
                body = unflatten_record(body, sep=self.sep)
            for key, value in body.items():
                self._append_value(record, key, value)
        return root

    def write_stream(self, stream: TextIO, table: Table, *, appending: bool) -> None:
        root = self.build(table)
        if self.pretty:
            ET.indent(root, space=self.indent)
        if self.xml_declaration:
            stream.write(f'<?xml version="1.0" encoding="{self.encoding.upper()}"?>\n')
        stream.write(ET.tostring(root, encoding="unicode"))
        stream.write("\n")

    def read_existing(self, target: Path) -> Table:
        source = XmlSource(target, record_path=self.record_tag, flatten=self.unflatten, sep=self.sep, encoding=self.encoding, compression=self.compression)
        return source.read()
