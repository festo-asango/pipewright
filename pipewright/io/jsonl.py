"""JSON Lines (newline-delimited JSON) sources and sinks.

The source streams one object per line and applies a bad-line policy:
``raise`` on the first malformed line, ``skip`` it (counting it in the run
metrics), or ``collect`` it into :attr:`JsonLinesSource.errors` for later
inspection.  ``max_errors`` aborts a read that produces too many bad lines
even under the lenient policies.
"""

from __future__ import annotations

import dataclasses
import decimal
import itertools
import json
from pathlib import Path
from typing import Any, Iterable, Iterator, TextIO

from ..core.errors import ConnectorError, TypeCoercionError
from ..core.registry import SINKS, SOURCES
from ..core.schema import Schema
from ..core.table import Table
from .base import FileSink, FileSource, check_choice, check_non_negative
from .compression import NONE, resolve_compression
from .flatten import flatten_record, unflatten_record
from .values import check_decimal_as, to_json_row

_MAX_TEXT = 200


@dataclasses.dataclass(frozen=True)
class BadLine:
    """A line that could not be turned into a row."""

    source: str
    line_number: int
    text: str
    error: str

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    def __str__(self) -> str:
        return f"{self.source}:{self.line_number}: {self.error}"


class _Parser:
    """Stateful line parser shared by the file and HTTP code paths."""

    def __init__(self, owner: "JsonLinesSource", label: str, ctx: Any) -> None:
        self.owner = owner
        self.label = label
        self.ctx = ctx
        self.bad = 0
        self._decoder = json.JSONDecoder(parse_float=decimal.Decimal if owner.use_decimal else float)

    def reject(self, line_number: int, text: str, error: str) -> None:
        owner = self.owner
        if owner.on_error == "raise":
            raise ConnectorError(
                f"{self.label}, line {line_number}: {error}",
                details={"source": self.label, "line": line_number},
            )
        self.bad += 1
        bad = BadLine(self.label, line_number, text[:_MAX_TEXT], error)
        if owner.on_error == "collect":
            owner.errors.append(bad)
        metrics = getattr(self.ctx, "metrics", None)
        if metrics is not None:
            metrics.incr("bad_lines")
        logger = getattr(self.ctx, "logger", None)
        if logger is not None:
            logger.warning("skipping bad line %s", bad)
        if owner.max_errors is not None and self.bad > owner.max_errors:
            raise ConnectorError(
                f"{self.label}: more than {owner.max_errors} bad lines (last at line {line_number}: {error})",
                details={"source": self.label, "bad_lines": self.bad},
            )

    def rows(self, lines: Iterable[str], schema: Schema | None) -> Iterator[dict[str, Any]]:
        owner = self.owner
        for number, raw in enumerate(lines, start=1):
            text = raw.strip()
            if not text:
                continue
            try:
                value = self._decoder.decode(text)
            except json.JSONDecodeError as exc:
                self.reject(number, text, f"invalid JSON: {exc.msg} at column {exc.colno}")
                continue
            if not isinstance(value, dict):
                if owner.value_column is None:
                    self.reject(number, text, f"expected a JSON object, found {type(value).__name__}")
                    continue
                value = {owner.value_column: value}
            if owner.flatten:
                value = flatten_record(value, sep=owner.sep, max_depth=owner.max_depth)
            if schema is not None:
                try:
                    value = schema.coerce_row(value)
                except TypeCoercionError as exc:
                    self.reject(number, text, exc.message)
                    continue
            yield value
