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
