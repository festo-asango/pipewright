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


def concat_tables(tables: Sequence[Table], schema: Schema | None = None) -> Table:
    """Concatenate tables, widening and coercing when their schemas differ."""
    if not tables:
        return Table.empty(schema)
    if len(tables) == 1 and (schema is None or tables[0].schema == schema):
        return tables[0]
    merged = schema
    if merged is None:
        first = tables[0].schema
        merged = first if all(t.schema == first for t in tables) else merge_table_schemas(tables)
    rows: list[dict[str, Any]] = []
    for table in tables:
        if table.schema == merged:
            rows.extend(table.rows)
        else:
            rows.extend(merged.coerce_row(row) for row in table.rows)
    return Table(merged, rows, validate=False)


def check_choice(option: str, value: Any, choices: Sequence[str]) -> str:
    """Validate an enumerated option and return it."""
    if value not in choices:
        raise ConfigError(
            f"invalid {option} {value!r}; expected one of {', '.join(map(repr, choices))}",
            details={"option": option, "value": value},
        )
    return value


def check_non_negative(option: str, value: int | None, *, allow_none: bool = True) -> int | None:
    """Validate a count option such as ``limit`` or ``skip_rows``."""
    if value is None and allow_none:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ConfigError(f"{option} must be a non-negative integer, got {value!r}")
    return value


class FileSource(InheritedOptions, Source):
    """Base class for sources reading one or more local files.

    Options shared by every file source:

    ``path``
        File, directory, glob pattern or a list of them.
    ``encoding`` / ``encoding_errors``
        Text codec (``auto`` guesses) and decoding error handler; a
        byte-order mark always wins.
    ``compression``
        ``infer`` (extension, then magic bytes) or an explicit codec.
    ``member``
        Member to read from zip archives holding several files.
    ``schema``
        Explicit schema (see :func:`~pipewright.io.sidecar.parse_schema`),
        ``"sidecar"`` or a schema file path.
    ``source_file_column`` / ``source_file_style``
        Add a column naming the file each row came from.
    ``limit``
        Stop after this many rows in total.
    """

    #: Text sources read through a decoder; binary ones override ``text_mode``.
    text_mode: ClassVar[bool] = True

    def __init__(
        self,
        path: PathSpec,
        *,
        encoding: str = "utf-8",
        encoding_errors: str = "strict",
        compression: str | None = "infer",
        member: str | None = None,
        schema: Any = None,
        source_file_column: str | None = None,
        source_file_style: str = "path",
        limit: int | None = None,
    ) -> None:
        self.path = path
        self.encoding = normalize_encoding(encoding)
        self.encoding_errors = validate_errors(encoding_errors)
        normalize_compression(compression)
        self.compression = compression
        self.member = member
        self.schema_option = schema
        self._static_schema = None if is_sidecar_spec(schema) else resolve_schema_option(schema)
        if source_file_column is not None and not str(source_file_column).strip():
            raise ConfigError("source_file_column must be a non-empty column name")
        self.source_file_column = source_file_column
        self.source_file_style = check_choice("source_file_style", source_file_style, ("path", "name", "stem", "relative"))
        self.limit = check_non_negative("limit", limit)

    # -- files ---------------------------------------------------------------

    def files(self, ctx: Any = None) -> list[Path]:
        """Concrete files this source reads, in order."""
        return expand_paths(self.path, ctx)

    def codec_for(self, path: Path) -> str:
        """Compression codec used for ``path``."""
        return resolve_compression(path, self.compression)

    @contextlib.contextmanager
    def open_binary(self, path: Path) -> Iterator[BinaryIO]:
        """Open ``path`` as decompressed bytes."""
        stream = open_binary_reader(path, self.codec_for(path), member=self.member)
        try:
            yield stream
        finally:
            stream.close()

    @contextlib.contextmanager
    def open_text(self, path: Path, *, newline: str | None = "") -> Iterator[TextIO]:
        """Open ``path`` as decoded text with BOM handling."""
        with self.open_binary(path) as binary:
            text = open_text_reader(binary, self.encoding, errors=self.encoding_errors, newline=newline)
            try:
                yield text
            except UnicodeDecodeError as exc:
                raise ConnectorError(
                    f"cannot decode {path} as {text.encoding}: {exc.reason} at byte {exc.start}; "
                    "set 'encoding' (or encoding='auto') or encoding_errors='replace'",
                    details={"path": str(path), "encoding": text.encoding},
                ) from exc
            finally:
                with contextlib.suppress(ValueError):
                    text.detach()

    def schema_for(self, path: Path | None, ctx: Any = None) -> Schema | None:
        """Explicit schema for ``path`` (resolving sidecars), or ``None``."""
        if self._static_schema is not None:
            return self._static_schema
        if is_sidecar_spec(self.schema_option) and path is not None:
            return resolve_schema_option(self.schema_option, path, ctx)
        return None

    # -- subclass hooks --------------------------------------------------------

    @abc.abstractmethod
    def read_file(self, path: Path, ctx: Any = None) -> Table:
        """Parse a single file into a table."""

    def iter_file_batches(self, path: Path, batch_size: int, ctx: Any = None) -> Iterator[Table]:
        """Yield one file in batches; formats that can stream override this."""
        yield from self.read_file(path, ctx).batches(batch_size)

    # -- Source API ------------------------------------------------------------

    def _with_source(self, table: Table, path: Path, base: Path | None) -> Table:
        column = self.source_file_column
        if not column:
            return table
        if column in table.schema:
            raise ConnectorError(
                f"source_file_column {column!r} clashes with a column in {path}",
                details={"path": str(path), "column": column},
            )
        label = source_label(path, self.source_file_style, base)
        schema = table.schema.append(Field(column, DataType.STRING, nullable=False))
        rows = [{**row, column: label} for row in table.rows]
        return Table(schema, rows, validate=False)

    def _base_dir(self, ctx: Any) -> Path | None:
        if self.source_file_style != "relative":
            return None
        workdir = getattr(ctx, "workdir", None)
        return Path(workdir) if workdir is not None else None

    def read(self, ctx: Any = None) -> Table:
        tables: list[Table] = []
        remaining = self.limit
        files = self.files(ctx)
        base = self._base_dir(ctx)
        for path in files:
            if remaining == 0:
                break
            check_cancelled(ctx)
            table = self.read_file(path, ctx)
            if remaining is not None:
                table = table.head(remaining)
                remaining -= len(table)
            tables.append(self._with_source(table, path, base))
        try:
            result = concat_tables(tables, None) if tables else Table.empty(self.schema() or Schema())
        except SchemaError as exc:
            raise ConnectorError(f"files in {describe_spec(self.path)} have incompatible schemas: {exc.message}") from exc
        record_read(ctx, self.name, len(result), files=len(tables))
        return result

    def iter_batches(self, batch_size: int = 10_000, ctx: Any = None) -> Iterator[Table]:
        if batch_size <= 0:
            raise ConfigError("batch_size must be positive")
        remaining = self.limit
        base = self._base_dir(ctx)
        for path in self.files(ctx):
            for batch in self.iter_file_batches(path, batch_size, ctx):
                if remaining is not None:
                    if remaining <= 0:
                        return
                    batch = batch.head(remaining)
                    remaining -= len(batch)
                check_cancelled(ctx)
                record_read(ctx, self.name, len(batch))
                yield self._with_source(batch, path, base)
            if remaining is not None and remaining <= 0:
                return

    def schema(self) -> Schema | None:
        static = self._static_schema
        if static is None or not self.source_file_column:
            return static
        return static.append(Field(self.source_file_column, DataType.STRING, nullable=False))

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {"type": self.name or type(self).__name__, "path": describe_spec(self.path)}
        if self.compression not in (None, "infer"):
            info["compression"] = self.compression
        if self.encoding != "utf-8":
            info["encoding"] = self.encoding
        return info


class FileSink(InheritedOptions, Sink):
    """Base class for sinks writing a single local file.

    Options shared by every file sink:

    ``path``
        Target file; relative paths resolve against the run's working directory.
    ``mode``
        ``overwrite`` (default, atomic), ``append``, ``error`` if the target
        exists, or ``ignore`` (skip silently).
    ``encoding`` / ``encoding_errors`` / ``bom``
        Output codec, encoding error handler, and whether to write a
        byte-order mark.
    ``compression`` / ``compresslevel``
        ``infer`` from the extension or an explicit codec.
    ``atomic``
        Write to a temporary file and rename it into place (overwrite only).
    ``columns``
        Subset and order of columns to write.
    ``schema_sidecar``
        Also write ``<file>.schema.json`` describing the columns.
    """

    #: Whether new rows can simply be written after the existing content.
    #: Formats with a closing structure (a JSON array, an XML root) set this
    #: to ``False`` and are appended to by rewriting the merged result.
    streaming_append: ClassVar[bool] = True
    #: Newline translation passed to the text writer.
    newline: ClassVar[str | None] = ""

    def __init__(
        self,
        path: str | os.PathLike,
        *,
        mode: str = "overwrite",
        encoding: str = "utf-8",
        encoding_errors: str = "strict",
        bom: bool = False,
        compression: str | None = "infer",
        compresslevel: int | None = None,
        atomic: bool = True,
        columns: Sequence[str] | None = None,
        schema_sidecar: bool = False,
    ) -> None:
        if not isinstance(path, (str, os.PathLike)):
            raise ConfigError(f"{self.name or type(self).__name__} sink needs a single file path, got {path!r}")
        self.path = path
        self.mode = WriteMode.parse(mode)
        self.encoding = normalize_encoding(encoding)
        self.encoding_errors = validate_errors(encoding_errors)
        self.bom = bool(bom)
        normalize_compression(compression)
        self.compression = compression
        if compresslevel is not None and not 0 <= int(compresslevel) <= 9:
            raise ConfigError(f"compresslevel must be between 0 and 9, got {compresslevel!r}")
        self.compresslevel = compresslevel
        self.atomic = bool(atomic)
        self.columns = list(columns) if columns is not None else None
        self.schema_sidecar = bool(schema_sidecar)

    def target(self, ctx: Any = None) -> Path:
        """Resolved output path."""
        return resolve_path(self.path, ctx)

    def prepare_table(self, table: Table) -> Table:
        """Restrict ``table`` to the configured columns."""
        if self.columns is None:
            return table
        return table.select(self.columns)

    @abc.abstractmethod
    def write_stream(self, stream: TextIO, table: Table, *, appending: bool) -> None:
        """Render ``table`` to ``stream``; ``appending`` continues an existing file."""

    def check_append(self, target: Path, table: Table) -> Table:
        """Validate (and possibly reorder) ``table`` before appending to ``target``."""
        return table

    def read_existing(self, target: Path) -> Table:
        """Load the current content of ``target`` for formats without streaming append."""
        raise ConnectorError(
            f"{self.name or type(self).__name__} sink cannot append to an existing file",
            details={"path": str(target)},
        )

    def write(self, table: Table, ctx: Any = None) -> WriteResult:
        target = self.target(ctx)
        table = self.prepare_table(table)
        if not prepare_target(target, self.mode):
            return WriteResult(0, str(target), 0, {"skipped": True, "mode": self.mode.value})
        mode = self.mode
        appending = will_append(target, mode)
        written_rows = len(table)
        if appending and not self.streaming_append:
            table = concat_tables([self.read_existing(target), table])
            mode, appending = WriteMode.OVERWRITE, False
        elif appending:
            table = self.check_append(target, table)
        size_before = target.stat().st_size if appending else 0
        try:
            with open_text_output(
                target,
                mode=mode,
                encoding=self.encoding,
                errors=self.encoding_errors,
                bom=self.bom,
                newline=self.newline,
                compression=self.compression,
                atomic=self.atomic,
                compresslevel=self.compresslevel,
            ) as stream:
                self.write_stream(stream, table, appending=appending)
        except UnicodeEncodeError as exc:
            raise ConnectorError(
                f"cannot encode data for {target} as {self.encoding}: {exc.reason}; use a UTF encoding or encoding_errors='replace'",
                details={"path": str(target)},
            ) from exc
        except OSError as exc:
            raise ConnectorError(f"cannot write {target}: {exc}", details={"path": str(target)}) from exc
        size = target.stat().st_size - size_before
        if self.schema_sidecar:
            write_schema_sidecar(target, table.schema, fmt=self.name, rows=len(table))
        record_write(ctx, self.name, written_rows, bytes_written=size, files=1)
        codec = resolve_compression(target, self.compression, sniff=False)
        metadata: dict[str, Any] = {"mode": self.mode.value, "appended": appending}
        if codec != NONE:
            metadata["compression"] = codec
        return WriteResult(written_rows, str(target), size, metadata)

    def describe(self) -> dict[str, Any]:
        return {"type": self.name or type(self).__name__, "path": os.fspath(self.path), "mode": self.mode.value}
