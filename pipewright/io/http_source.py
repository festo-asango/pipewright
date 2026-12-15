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

    def _request(self, url: str) -> urllib.request.Request:
        data = None
        headers = dict(self.headers)
        if self.json_body is not None:
            data = json.dumps(self.json_body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        return urllib.request.Request(url, data=data, headers=headers, method=self.method)

    def _sleep(self, seconds: float, ctx: Any) -> None:
        token = getattr(ctx, "cancel_token", None)
        if token is not None and hasattr(token, "wait"):
            token.wait(seconds)
            check_cancelled(ctx)
        else:
            time.sleep(seconds)

    def _delay(self, attempt: int, headers: Any = None) -> float:
        requested = retry_after_seconds(headers)
        if requested is not None:
            return min(requested, self.max_backoff)
        base = self.backoff * (2 ** attempt)
        return min(base + random.uniform(0, self.backoff / 2), self.max_backoff)

    def fetch(self, url: str, ctx: Any = None) -> HttpResponse:
        """GET (or the configured method) one URL with retries."""
        attempt = 0
        while True:
            check_cancelled(ctx)
            try:
                with urllib.request.urlopen(self._request(url), timeout=self.timeout) as response:
                    body = response.read()
                    result = HttpResponse(response.geturl(), response.status, response.headers, body)
                break
            except urllib.error.HTTPError as exc:
                if exc.code in self.retry_statuses and attempt < self.retries:
                    self._sleep(self._delay(attempt, exc.headers), ctx)
                    attempt += 1
                    continue
                excerpt = exc.read()[:_ERROR_EXCERPT].decode("utf-8", errors="replace") if exc.fp else ""
                raise ConnectorError(
                    f"HTTP {exc.code} {exc.reason} from {url}",
                    details={"url": url, "status": exc.code, "body": excerpt},
                ) from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if attempt < self.retries:
                    self._sleep(self._delay(attempt), ctx)
                    attempt += 1
                    continue
                reason = getattr(exc, "reason", exc)
                raise ConnectorError(
                    f"request to {url} failed after {attempt + 1} attempt(s): {reason}",
                    details={"url": url, "attempts": attempt + 1},
                ) from exc
        encoding = (result.headers.get("Content-Encoding") or "").lower()
        if encoding in ("gzip", "x-gzip"):
            result.body = decompress_bytes(result.body, GZIP)
        elif encoding == "deflate":
            try:
                result.body = zlib.decompress(result.body)
            except zlib.error:
                result.body = zlib.decompress(result.body, -zlib.MAX_WBITS)
        return result

    # -- parsing -------------------------------------------------------------------

    def detect(self, response: HttpResponse) -> str:
        """Payload format for ``response`` when ``format="auto"``."""
        if self.format != "auto":
            return self.format
        content_type = response.content_type
        for marker, fmt in _CONTENT_TYPES:
            if marker in content_type:
                return fmt
        by_extension = format_from_extension(urllib.parse.urlsplit(response.url).path)
        if by_extension in ("json", "jsonl", "csv", "tsv"):
            return by_extension
        head = response.body.lstrip()[:1]
        if head in (b"{", b"["):
            lines = [line for line in response.body.splitlines() if line.strip()]
            return "jsonl" if len(lines) > 1 and all(line.lstrip().startswith(b"{") for line in lines[:5]) else "json"
        return "csv"

    def _text(self, response: HttpResponse) -> str:
        encoding = self.encoding or response.charset or "utf-8"
        # utf-8-sig also strips a byte-order mark some servers prepend.
        codec = "utf-8-sig" if encoding.lower().replace("_", "-") in ("utf-8", "utf8") else encoding
        try:
            return response.body.decode(codec)
        except (UnicodeDecodeError, LookupError) as exc:
            raise ConnectorError(f"cannot decode response from {response.url} as {encoding}: {exc}") from exc

    def _json_rows(self, response: HttpResponse) -> tuple[list[dict[str, Any]], Any]:
        text = self._text(response)
        try:
            document = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConnectorError(
                f"invalid JSON from {response.url} at line {exc.lineno}, column {exc.colno}: {exc.msg}",
                details={"url": response.url},
            ) from exc
        rows = extract_records(document, records_path=self.records_path, flatten=self.flatten, sep=self.sep)
        return rows, document

    def _jsonl_rows(self, response: HttpResponse) -> list[dict[str, Any]]:
        rows = []
        for number, line in enumerate(self._text(response).splitlines(), start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ConnectorError(f"invalid JSON line {number} from {response.url}: {exc.msg}", details={"url": response.url, "line": number}) from exc
            rows.extend(extract_records(value, flatten=self.flatten, sep=self.sep))
        return rows

    def _next_url(self, response: HttpResponse, document: Any) -> str | None:
        if self.next_field and isinstance(document, (dict, list)):
            candidate = get_dotted(document, self.next_field, sep=self.sep, default=None)
            if isinstance(candidate, str) and candidate.strip():
                return urllib.parse.urljoin(response.url, candidate.strip())
        if self.follow_links:
            link = parse_link_header(response.headers.get("Link")).get("next")
            if link:
                return urllib.parse.urljoin(response.url, link)
        return None

    # -- Source API ------------------------------------------------------------------

    def _page_url(self, page: int) -> str:
        params = dict(self.params)
        if self.page_param:
            params[self.page_param] = page
        return with_query(self.url, params)

    def read(self, ctx: Any = None) -> Table:
        rows: list[dict[str, Any]] = []
        tables: list[Table] = []
        seen: set[str] = set()
        url: str | None = self._page_url(self.start_page)
        page = self.start_page
        for _ in range(self.max_pages):
            if url is None or url in seen:
                break
            seen.add(url)
            response = self.fetch(url, ctx)
            fmt = self.detect(response)
            document: Any = None
            if fmt == "json":
                page_rows, document = self._json_rows(response)
                rows.extend(page_rows)
                count = len(page_rows)
            elif fmt == "jsonl":
                page_rows = self._jsonl_rows(response)
                rows.extend(page_rows)
                count = len(page_rows)
            else:
                reader_cls = TsvSource if fmt == "tsv" else CsvSource
                options = {"schema": self.explicit_schema, **self.csv_options}
                table = reader_cls(response.url, **options).read_text(self._text(response), response.url)
                tables.append(table)
                count = len(table)
            total = len(rows) + sum(len(t) for t in tables)
            if self.limit is not None and total >= self.limit:
                break
            next_url = self._next_url(response, document)
            if next_url is None and self.page_param and count:
                page += 1
                next_url = self._page_url(page)
            url = next_url
        if tables:
            result = concat_tables(tables)
        else:
            result = rows_to_table(rows, self.explicit_schema, label=self.url)
        if self.limit is not None:
            result = result.head(self.limit)
        record_read(ctx, self.name, len(result))
        return result

    def schema(self) -> Schema | None:
        return self.explicit_schema

    def describe(self) -> dict[str, Any]:
        return {"type": self.name, "url": self.url, "format": self.format}
