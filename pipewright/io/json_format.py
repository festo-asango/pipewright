"""JSON documents: an array of objects, or objects nested inside a document.

The source locates the records with ``records_path`` (``data.items``,
``results.*.rows``), optionally flattens nested objects into dotted column
names and either applies an explicit schema or infers one.  The sink writes
an array of objects (pretty or compact), can nest dotted columns back into
objects and can wrap the array inside an envelope at ``records_path``.
"""

from __future__ import annotations

import decimal
import io
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, TextIO

from ..core.errors import ConnectorError
from ..core.registry import SINKS, SOURCES
from ..core.schema import Schema
from ..core.table import Table
from .base import FileSink, FileSource, check_choice
from .flatten import flatten_record, get_dotted, set_dotted, unflatten_record
from .values import check_decimal_as, coerce_rows, to_json_row


def extract_records(
    document: Any,
    *,
    records_path: str | None = None,
    orient: str = "records",
    flatten: bool = False,
    sep: str = ".",
    max_depth: int | None = None,
    lists: str = "keep",
    value_column: str = "value",
) -> list[dict[str, Any]]:
    """Turn a parsed JSON document into row dictionaries.

    * a list yields one row per element (non-object elements are wrapped as
      ``{value_column: element}``);
    * an object yields a single row, unless ``orient="columns"`` where it
      maps column names to equally long value lists.
    """
    node = get_dotted(document, records_path, sep=sep) if records_path else document
    if orient == "columns":
        if not isinstance(node, Mapping):
            raise ConnectorError("orient='columns' expects an object mapping column names to lists")
        lengths = {key: len(values) for key, values in node.items() if isinstance(values, list)}
        if len(lengths) != len(node) or len(set(lengths.values())) > 1:
            raise ConnectorError("orient='columns' requires every value to be a list of the same length", details={"lengths": lengths})
        count = next(iter(lengths.values()), 0)
        rows = [{key: node[key][i] for key in node} for i in range(count)]
    elif isinstance(node, list):
        rows = [dict(item) if isinstance(item, Mapping) else {value_column: item} for item in node]
    elif isinstance(node, Mapping):
        rows = [dict(node)]
    elif node is None:
        rows = []
    else:
        rows = [{value_column: node}]
    if flatten:
        rows = [flatten_record(row, sep=sep, max_depth=max_depth, lists=lists) for row in rows]
    return rows
