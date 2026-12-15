"""Shared machinery for file-based sources and sinks.

:class:`FileSource` handles path expansion (globs, directories, lists),
transparent decompression, encoding detection, the optional source-file
column, row limits, schema options and metrics; subclasses only parse one
file.  :class:`FileSink` handles write modes, atomic replacement,
compression, encodings, schema sidecars and metrics; subclasses only render a
table to a text stream.
"""

from __future__ import annotations

import abc
import contextlib
import inspect
import os
from pathlib import Path
from typing import Any, BinaryIO, ClassVar, Iterator, Sequence, TextIO

from ..core.errors import ConfigError, ConnectorError, SchemaError
from ..core.interfaces import Sink, Source, WriteResult
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType
from .compression import NONE, normalize_compression, open_binary_reader, resolve_compression
from .encoding import normalize_encoding, open_text_reader, validate_errors
from .paths import (
    PathSpec,
    WriteMode,
    describe_spec,
    expand_paths,
    prepare_target,
    resolve_path,
    source_label,
    will_append,
)
from .sidecar import is_sidecar_spec, resolve_schema_option, write_schema_sidecar
from .writing import open_text_output


class InheritedOptions:
    """Make ``from_options`` see constructor options declared by base classes.

    Connector subclasses declare their own options and forward the rest with
    ``**options``.  The default :meth:`Configurable.option_names` would then
    report only the subclass parameters and accept anything; this mixin walks
    the MRO, collecting parameters until a constructor without ``**kwargs``
    ends the chain, so unknown options are still rejected with a clear error.
    """

    @classmethod
    def _option_chain(cls) -> tuple[list[str], list[str], bool]:
        required: list[str] = []
        optional: list[str] = []
        seen: set[str] = set()
        for klass in cls.__mro__:
            if klass is object:
                break
            init = klass.__dict__.get("__init__")
            if init is None:
                continue
            forwards = False
            for param in list(inspect.signature(init).parameters.values())[1:]:
                if param.kind is param.VAR_KEYWORD:
                    forwards = True
                    continue
                if param.kind is param.VAR_POSITIONAL or param.name in seen:
                    continue
                seen.add(param.name)
                (required if param.default is param.empty else optional).append(param.name)
            if not forwards:
                return required, optional, False
        return required, optional, True

    @classmethod
    def option_names(cls) -> tuple[list[str], list[str]]:
        required, optional, _ = cls._option_chain()
        return required, optional

    @classmethod
    def accepts_extra_options(cls) -> bool:
        return cls._option_chain()[2]


def record_read(ctx: Any, connector: str, rows: int, *, files: int = 0) -> None:
    """Add read counters to ``ctx.metrics`` (no-op without a context)."""
    metrics = getattr(ctx, "metrics", None)
    if metrics is None:
        return
    metrics.incr("rows_read", rows)
    metrics.incr(f"{connector or 'source'}.rows_read", rows)
    if files:
        metrics.incr("files_read", files)
    logger = getattr(ctx, "logger", None)
    if logger is not None:
        logger.debug("read %d rows from %s", rows, connector)


def record_write(ctx: Any, connector: str, rows: int, *, bytes_written: int | None = None, files: int = 0) -> None:
    """Add write counters to ``ctx.metrics`` (no-op without a context)."""
    metrics = getattr(ctx, "metrics", None)
    if metrics is None:
        return
    metrics.incr("rows_written", rows)
    metrics.incr(f"{connector or 'sink'}.rows_written", rows)
    if bytes_written:
        metrics.incr("bytes_written", bytes_written)
    if files:
        metrics.incr("files_written", files)
    logger = getattr(ctx, "logger", None)
    if logger is not None:
        logger.debug("wrote %d rows with %s", rows, connector)


def check_cancelled(ctx: Any) -> None:
    """Raise :class:`~pipewright.core.errors.Cancelled` if the run was cancelled."""
    checker = getattr(ctx, "check_cancelled", None)
    if callable(checker):
        checker()


def merge_table_schemas(tables: Sequence[Table]) -> Schema:
    """Union of the tables' schemas, widening conflicting types.

    A column that holds only nulls in one table (for example an empty CSV
    column, inferred as a string) does not widen the type it has elsewhere.
    """
    merged: Schema | None = None
    declared: dict[str, DataType] = {}
    for table in tables:
        nulls = table.count_nulls()
        schema = Schema(
            field.with_type(DataType.NULL) if nulls[field.name] == len(table) else field for field in table.schema
        )
        for field in table.schema:
            declared.setdefault(field.name, field.dtype)
        merged = schema if merged is None else merged.merge(schema)
    if merged is None:
        return Schema()
    return Schema(field.with_type(declared[field.name]) if field.dtype is DataType.NULL else field for field in merged)
