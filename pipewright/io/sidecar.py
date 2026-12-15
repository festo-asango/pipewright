"""Schema sidecar files and schema option parsing.

A sidecar is a small JSON document stored next to a data file
(``orders.csv`` -> ``orders.csv.schema.json``) recording the column types the
file was written with, so that text formats can be read back losslessly
without type inference.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError, SchemaError
from ..core.schema import Field, Schema
from .writing import write_text_file

SIDECAR_SUFFIX = ".schema.json"
SIDECAR_VERSION = 1

#: Values of the ``schema`` option that mean "use the sidecar next to the data".
_SIDECAR_KEYWORDS = frozenset({"sidecar", "auto"})


def sidecar_path(data_path: str | os.PathLike, suffix: str = SIDECAR_SUFFIX) -> Path:
    """Location of the sidecar for ``data_path``."""
    path = Path(data_path)
    return path.with_name(path.name + suffix)


def write_schema_sidecar(
    data_path: str | os.PathLike,
    schema: Schema,
    *,
    fmt: str | None = None,
    rows: int | None = None,
    extra: Mapping[str, Any] | None = None,
    suffix: str = SIDECAR_SUFFIX,
) -> Path:
    """Write the sidecar for ``data_path`` atomically and return its path."""
    document: dict[str, Any] = {
        "version": SIDECAR_VERSION,
        "schema": schema.to_dict(),
        "written_at": _dt.datetime.now(tz=_dt.timezone.utc).isoformat(timespec="seconds"),
    }
    if fmt:
        document["format"] = fmt
    if rows is not None:
        document["rows"] = rows
    if extra:
        document["metadata"] = dict(extra)
    target = sidecar_path(data_path, suffix)
    write_text_file(target, json.dumps(document, indent=2, sort_keys=False, default=str) + "\n")
    return target


def read_sidecar_document(data_path: str | os.PathLike, *, suffix: str = SIDECAR_SUFFIX) -> dict[str, Any] | None:
    """Parsed sidecar for ``data_path`` or ``None`` if there is none."""
    target = sidecar_path(data_path, suffix)
    if not target.is_file():
        return None
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConnectorError(f"cannot read schema sidecar {target}: {exc}", details={"path": str(target)}) from exc
    if not isinstance(document, dict):
        raise ConnectorError(f"schema sidecar {target} must contain a JSON object", details={"path": str(target)})
    return document


def read_schema_sidecar(
    data_path: str | os.PathLike, *, required: bool = False, suffix: str = SIDECAR_SUFFIX
) -> Schema | None:
    """Schema recorded next to ``data_path``.

    Accepts both full sidecar documents and bare schema JSON.  Returns
    ``None`` when no sidecar exists, unless ``required``.
    """
    document = read_sidecar_document(data_path, suffix=suffix)
    if document is None:
        if required:
            target = sidecar_path(data_path, suffix)
            raise ConnectorError(f"schema sidecar not found: {target}", details={"path": str(target)})
        return None
    payload = document.get("schema", document)
    try:
        return Schema.from_dict(payload)
    except (SchemaError, TypeError, AttributeError) as exc:
        raise ConnectorError(f"invalid schema in sidecar for {data_path}: {exc}") from exc


def parse_schema(spec: Any) -> Schema | None:
    """Build a :class:`Schema` from the many shapes configs use.

    Accepted: ``None``, a :class:`Schema`, a mapping ``{"col": "type"}`` or
    ``{"fields": [...]}``, a list of field dicts or ``"name:type"`` strings, a
    comma-separated ``"id:int, name:string"`` string, or a JSON document.
    """
    if spec is None or isinstance(spec, Schema):
        return spec
    try:
        if isinstance(spec, str):
            text = spec.strip()
            if text.startswith(("{", "[")):
                return Schema.from_json(text)
            return Schema(Field.from_dict(part) for part in text.split(",") if part.strip())
        if isinstance(spec, Mapping):
            return Schema.from_dict(spec)
        if isinstance(spec, Sequence):
            return Schema(item if isinstance(item, Field) else Field.from_dict(item) for item in spec)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid schema JSON: {exc.msg}") from exc
    raise ConfigError(f"invalid schema specification of type {type(spec).__name__}")


def resolve_schema_option(spec: Any, data_path: str | os.PathLike | None = None, ctx: Any = None) -> Schema | None:
    """Resolve a connector's ``schema`` option for a particular data file.

    Besides everything :func:`parse_schema` accepts, the option may be
    ``"sidecar"`` (read the sidecar next to ``data_path``; ``"auto"`` does the
    same but tolerates a missing sidecar) or a path to a ``.json`` schema file.
    """
    if isinstance(spec, str):
        keyword = spec.strip().lower()
        if keyword in _SIDECAR_KEYWORDS:
            if data_path is None:
                raise ConfigError("schema='sidecar' requires a file-based connector")
            return read_schema_sidecar(data_path, required=keyword == "sidecar")
        if keyword.endswith(".json") and not keyword.startswith(("{", "[")):
            resolver = getattr(ctx, "resolve_path", None)
            schema_file = Path(resolver(spec)) if callable(resolver) else Path(spec).expanduser()
            try:
                return Schema.from_json(schema_file.read_text(encoding="utf-8"))
            except OSError as exc:
                raise ConfigError(f"cannot read schema file {schema_file}: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise ConfigError(f"invalid JSON in schema file {schema_file}: {exc.msg}") from exc
    return parse_schema(spec)


def is_sidecar_spec(spec: Any) -> bool:
    """True when the schema option refers to per-file sidecars."""
    return isinstance(spec, str) and spec.strip().lower() in _SIDECAR_KEYWORDS
