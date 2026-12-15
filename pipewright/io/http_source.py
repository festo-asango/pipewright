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


def parse_link_header(value: str | None) -> dict[str, str]:
    """Map ``rel`` names to URLs from an RFC 8288 ``Link`` header."""
    links: dict[str, str] = {}
    if not value:
        return links
    for match in _LINK_RE.finditer(value):
        url, params = match.group(1), match.group(2)
        rel = re.search(r'rel\s*=\s*"?([^";]+)"?', params)
        if rel:
            for name in rel.group(1).split():
                links.setdefault(name.lower(), url)
    return links


def with_query(url: str, params: Mapping[str, Any] | None) -> str:
    """Add ``params`` to the query string of ``url`` (lists repeat the key)."""
    if not params:
        return url
    parts = urllib.parse.urlsplit(url)
    existing = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    added = []
    for key, value in params.items():
        if value is None:
            continue
        values = value if isinstance(value, (list, tuple)) else [value]
        added.extend((key, "true" if v is True else "false" if v is False else str(v)) for v in values)
    replaced = {key for key, _ in added}
    query = urllib.parse.urlencode([(k, v) for k, v in existing if k not in replaced] + added)
    return urllib.parse.urlunsplit(parts._replace(query=query))


def retry_after_seconds(headers: Any) -> float | None:
    """Seconds requested by a ``Retry-After`` header (delta or HTTP date)."""
    value = headers.get("Retry-After") if headers is not None else None
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())


@SOURCES.register(aliases=("https", "url", "rest"))
class HttpSource(InheritedOptions, Source):
    """Fetch tabular data from an HTTP endpoint.

    ``format`` is ``auto`` (from the content type, then the URL extension,
    then the body), ``json``, ``jsonl``, ``csv`` or ``tsv``.  JSON records are
    located with ``records_path`` and may be ``flatten``-ed; ``csv_options``
    are passed to :class:`~pipewright.io.csv_source.CsvSource`.

    Pagination: ``next_field`` is a dotted path to the next page URL in JSON
    bodies; ``follow_links`` follows ``Link`` headers; ``page_param`` sends
    an increasing page number (from ``start_page``) until a page is empty.
    ``max_pages`` bounds all of them.  Failed requests (network errors and
    ``retry_statuses``) are retried ``retries`` times with exponential
    ``backoff`` capped at ``max_backoff`` seconds.
    """

    name = "http"
    path_option: ClassVar[str] = "url"

    def __init__(
        self,
        url: str,
        *,
        format: str = "auto",
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        timeout: float = 30.0,
        retries: int = 2,
        backoff: float = 0.5,
        max_backoff: float = 30.0,
        retry_statuses: Sequence[int] = _RETRY_STATUSES,
        records_path: str | None = None,
        flatten: bool = False,
        sep: str = ".",
        next_field: str | None = None,
        follow_links: bool = True,
        page_param: str | None = None,
        start_page: int = 1,
        max_pages: int = 100,
        csv_options: Mapping[str, Any] | None = None,
        encoding: str | None = None,
        schema: Any = None,
        limit: int | None = None,
    ) -> None:
        parts = urllib.parse.urlsplit(url or "")
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ConfigError(f"http source needs an http(s) URL, got {url!r}")
        self.url = url
        self.format = check_choice("format", format, _FORMATS)
        self.method = method.upper()
        self.headers = {"User-Agent": "pipewright", "Accept-Encoding": "gzip, deflate", **dict(headers or {})}
        self.params = dict(params or {})
        self.json_body = json_body
        if timeout <= 0:
            raise ConfigError("timeout must be positive")
        self.timeout = float(timeout)
        if retries < 0 or backoff < 0:
            raise ConfigError("retries and backoff must not be negative")
        self.retries = int(retries)
        self.backoff = float(backoff)
        self.max_backoff = float(max_backoff)
        self.retry_statuses = frozenset(int(s) for s in retry_statuses)
        self.records_path = records_path
        self.flatten = bool(flatten)
        self.sep = sep
        self.next_field = next_field
        self.follow_links = bool(follow_links)
        self.page_param = page_param
        self.start_page = int(start_page)
        if max_pages < 1:
            raise ConfigError("max_pages must be at least 1")
        self.max_pages = int(max_pages)
        self.csv_options = dict(csv_options or {})
        self.encoding = encoding
        self.explicit_schema = parse_schema(schema)
        self.limit = limit

    # -- transport ---------------------------------------------------------------
