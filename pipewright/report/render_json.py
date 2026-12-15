"""JSON renderer: a structured, lossless-as-possible dump of a report.

The output wraps :meth:`Report.to_dict` in an envelope with a format tag
and version so consumers (the HTTP API, dashboards) can detect it.  Values
JSON cannot represent natively are converted: dates and times to ISO 8601
strings, durations to seconds, decimals to strings (so no precision is
lost), bytes to hex and non-finite floats to ``null``.  :func:`load_report`
reverses the dump.
"""

from __future__ import annotations

import base64
import datetime as _dt
import decimal
import json
import math
from typing import Any, Mapping

from ..core.errors import ConfigError
from ..core.registry import RENDERERS
from .base import Renderer
from .colfmt import format_rows, header_labels
from .document import Report, TableBlock

FORMAT_TAG = "pipewright.report"
FORMAT_VERSION = 1
BYTES_ENCODINGS = ("hex", "base64")


def to_jsonable(value: Any, *, bytes_encoding: str = "hex") -> Any:
    """Recursively convert ``value`` into JSON-compatible Python objects."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, decimal.Decimal):
        return str(value) if value.is_finite() else None
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        return base64.b64encode(raw).decode("ascii") if bytes_encoding == "base64" else raw.hex()
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v, bytes_encoding=bytes_encoding) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=repr) if isinstance(value, (set, frozenset)) else value
        return [to_jsonable(v, bytes_encoding=bytes_encoding) for v in items]
    if hasattr(value, "to_dict"):
        return to_jsonable(value.to_dict(), bytes_encoding=bytes_encoding)
    return str(value)


@RENDERERS.register("json")
class JsonRenderer(Renderer):
    """Structured JSON output.

    Options: ``indent`` (``None`` for compact output), ``sort_keys``,
    ``include_rows`` (drop table rows to keep only schemas and counts),
    ``respect_max_rows`` (apply each table's ``max_rows`` to the dump),
    ``formatted`` (add a ``display`` matrix of formatted cell strings next to
    the raw rows) and ``bytes_encoding`` (``hex`` or ``base64``).
    """

    name = "json"
    extensions = (".json",)
    media_type = "application/json"

    def __init__(
        self,
        indent: int | None = 2,
        sort_keys: bool = False,
        include_rows: bool = True,
        respect_max_rows: bool = False,
        formatted: bool = False,
        bytes_encoding: str = "hex",
    ) -> None:
        super().__init__()
        if bytes_encoding not in BYTES_ENCODINGS:
            raise ConfigError(f"unknown bytes encoding {bytes_encoding!r}", details={"available": list(BYTES_ENCODINGS)})
        self.indent = indent
        self.sort_keys = sort_keys
        self.include_rows = include_rows
        self.respect_max_rows = respect_max_rows
        self.formatted = formatted
        self.bytes_encoding = bytes_encoding

    def render(self, report: Report) -> str:
        if not isinstance(report, Report):
            raise ConfigError(f"json renderer expects a Report, got {type(report).__name__}")
        payload = self.document(report)
        return json.dumps(payload, indent=self.indent, sort_keys=self.sort_keys, ensure_ascii=False, allow_nan=False) + "\n"

    def document(self, report: Report) -> dict[str, Any]:
        """The envelope as a dictionary (before JSON encoding)."""
        body = report.to_dict()
        tables = iter(report.find(TableBlock))
        self._adjust_tables(body.get("blocks", []), tables)
        outline = [{"level": e.level, "title": e.title, "anchor": e.anchor} for e in report.outline()]
        envelope = {"format": FORMAT_TAG, "version": FORMAT_VERSION, "report": body}
        if outline:
            envelope["outline"] = outline
        return to_jsonable(envelope, bytes_encoding=self.bytes_encoding)

    def _adjust_tables(self, blocks: list[dict[str, Any]], tables: Any) -> None:
        """Apply row options to serialised table blocks (in document order)."""
        for data in blocks:
            if data.get("type") == "section":
                self._adjust_tables(data.get("blocks", []), tables)
                continue
            if data.get("type") != "table":
                continue
            block: TableBlock = next(tables)
            data["row_count"] = block.table.num_rows
            if self.respect_max_rows and block.max_rows is not None:
                data["rows"] = data["rows"][: block.max_rows]
            if self.formatted:
                visible = block.visible_table()
                formats = block.column_formats()
                data["display"] = {
                    "columns": header_labels(visible.columns, formats),
                    "align": [getattr(formats[c].align, "value", "left") for c in visible.columns],
                    "rows": format_rows(visible.rows, visible.columns, formats),
                }
            if not self.include_rows:
                data.pop("rows", None)


def load_report(text: str | bytes) -> Report:
    """Parse JSON produced by :class:`JsonRenderer` (or a bare ``Report.to_dict``) into a report."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid report JSON: {exc.msg}", details={"line": exc.lineno, "column": exc.colno}) from exc
    if not isinstance(data, dict):
        raise ConfigError("report JSON must be an object")
    if data.get("format") == FORMAT_TAG:
        version = data.get("version")
        if version != FORMAT_VERSION:
            raise ConfigError(f"unsupported report format version {version!r}", details={"supported": FORMAT_VERSION})
        data = data.get("report", {})
    return Report.from_dict(data)
