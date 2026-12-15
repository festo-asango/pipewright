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
