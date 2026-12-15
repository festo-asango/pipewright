"""Read JSON, JSON Lines or CSV data over HTTP(S) with :mod:`urllib`.

Features: custom headers and query parameters, JSON request bodies,
timeouts, retries with exponential backoff (honouring ``Retry-After``),
gzip/deflate response decoding, and three pagination styles: a "next" URL
inside the JSON body (``next_field``), the ``Link: <...>; rel="next"``
header, and page-number parameters (``page_param``).
"""

from __future__ import annotations

import dataclasses
import email.message
import email.utils
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, ClassVar, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError
from ..core.interfaces import Source
from ..core.registry import SOURCES
from ..core.schema import Schema
from ..core.table import Table
from .base import InheritedOptions, check_cancelled, check_choice, concat_tables, record_read
from .compression import GZIP, decompress_bytes
from .csv_source import CsvSource, TsvSource
from .detect import format_from_extension
from .flatten import get_dotted
from .json_format import extract_records, rows_to_table
from .sidecar import parse_schema

_FORMATS = ("auto", "json", "jsonl", "csv", "tsv")
_CONTENT_TYPES: tuple[tuple[str, str], ...] = (
    ("application/x-ndjson", "jsonl"),
    ("application/ndjson", "jsonl"),
    ("application/jsonl", "jsonl"),
    ("application/x-jsonlines", "jsonl"),
    ("application/json", "json"),
    ("+json", "json"),
    ("text/json", "json"),
    ("text/csv", "csv"),
    ("application/csv", "csv"),
    ("text/tab-separated-values", "tsv"),
)
_LINK_RE = re.compile(r'<([^>]+)>\s*((?:;\s*[^;,]+)*)')
_RETRY_STATUSES = (408, 425, 429, 500, 502, 503, 504)
_ERROR_EXCERPT = 300


@dataclasses.dataclass
class HttpResponse:
    """A fetched page: final URL, status, headers and decoded body bytes."""

    url: str
    status: int
    headers: email.message.Message
    body: bytes

    @property
    def content_type(self) -> str:
        return (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()

    @property
    def charset(self) -> str | None:
        return self.headers.get_content_charset() if hasattr(self.headers, "get_content_charset") else None
