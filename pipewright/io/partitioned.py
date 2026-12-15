"""Partitioned datasets: one directory level per partition column.

``PartitionedSink`` splits a table by the values of ``partition_by`` columns
and writes each part with any registered file sink into
``root/col=value/.../part-00000.csv``.  ``PartitionedSource`` walks such a
tree, prunes partitions with optional filters, reads every data file with
the matching source and restores the partition columns from the directory
names.  Values are percent-escaped in directory names, nulls use a
marker value, and a ``_schema.json`` file at the root records the full schema
so the partition columns come back with their original types.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import urllib.parse
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError
from ..core.interfaces import Sink, Source, WriteResult
from ..core.registry import SINKS, SOURCES
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType
from .base import InheritedOptions, check_cancelled, check_choice, concat_tables, record_read, record_write
from .compression import compression_suffix, normalize_compression
from .detect import extension_map, format_from_extension, open_sink, open_source
from .paths import is_ignored_name, natural_key, resolve_path
from .values import TextFormat, infer_text_column
from .writing import write_text_file

DEFAULT_NULL = "__null__"
DATASET_FILE = "_schema.json"
#: Characters escaped in directory names (Hive compatible), plus control characters.
_UNSAFE = set('"#%\'*/:=?\\\x7f{}[]^<>|')
_PART_DIR_RE = re.compile(r"^(?P<key>[^=]+)=(?P<value>.*)$")
_MODES = ("overwrite", "overwrite_partitions", "append", "error", "ignore")
_TEXT = TextFormat()


def escape_value(value: Any, null: str = DEFAULT_NULL) -> str:
    """Directory-safe text for a partition value."""
    if value is None:
        return null
    text = _TEXT.format(value)
    if text == "":
        return null
    return "".join(f"%{ord(ch):02X}" if ch in _UNSAFE or ord(ch) < 32 else ch for ch in text)


def unescape_value(text: str, null: str = DEFAULT_NULL) -> str | None:
    """Inverse of :func:`escape_value` (``None`` for the null marker)."""
    if text == null:
        return None
    return urllib.parse.unquote(text)


def partition_dir(keys: Sequence[str], values: Sequence[Any], null: str = DEFAULT_NULL) -> Path:
    """Relative directory for one combination of partition values."""
    return Path(*(f"{escape_value(key, null)}={escape_value(value, null)}" for key, value in zip(keys, values)))


def parse_partition_path(relative: Path, null: str = DEFAULT_NULL) -> dict[str, str | None]:
    """Partition values encoded in the directories of ``relative`` (a file path)."""
    values: dict[str, str | None] = {}
    for part in relative.parent.parts:
        match = _PART_DIR_RE.match(part)
        if match is None:
            raise ConnectorError(f"directory {part!r} is not a key=value partition", details={"path": str(relative)})
        values[urllib.parse.unquote(match.group("key"))] = unescape_value(match.group("value"), null)
    return values


def _extension_for(fmt: str) -> str:
    for ext, name in extension_map().items():
        if name == fmt:
            return ext
    return "." + fmt


def _read_dataset_file(root: Path) -> dict[str, Any] | None:
    target = root / DATASET_FILE
    if not target.is_file():
        return None
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConnectorError(f"cannot read {target}: {exc}", details={"path": str(target)}) from exc
    return document if isinstance(document, dict) else None


@SINKS.register(aliases=("hive",))
class PartitionedSink(InheritedOptions, Sink):
    """Write a table as a directory tree partitioned by column values.

    ``format`` names the file sink used for each part (any registered sink)
    and ``options`` are passed to it; ``compression`` adds a codec suffix to
    file names.  ``mode``: ``overwrite`` replaces the whole dataset,
    ``overwrite_partitions`` only the partitions present in the new data,
    ``append`` adds files, ``error`` fails if the dataset exists, ``ignore``
    skips the write.  ``max_rows_per_file`` splits large partitions.
    Partition columns are dropped from the files unless
    ``keep_partition_columns`` is set.
    """

    name = "partitioned"

    def __init__(
        self,
        path: str | os.PathLike,
        *,
        partition_by: str | Sequence[str],
        format: str = "csv",
        options: Mapping[str, Any] | None = None,
        mode: str = "overwrite",
        compression: str | None = None,
        file_prefix: str = "part",
        max_rows_per_file: int | None = None,
        keep_partition_columns: bool = False,
        null_value: str = DEFAULT_NULL,
        max_partitions: int = 10_000,
    ) -> None:
        self.path = path
        self.partition_by = [partition_by] if isinstance(partition_by, str) else list(partition_by)
        if not self.partition_by:
            raise ConfigError("partition_by needs at least one column")
        if len(set(self.partition_by)) != len(self.partition_by):
            raise ConfigError("partition_by lists a column twice")
        self.format = format
        self.options = dict(options or {})
        for reserved in ("path", "mode"):
            if reserved in self.options:
                raise ConfigError(f"option {reserved!r} is controlled by the partitioned sink")
        self.mode = check_choice("mode", mode, _MODES)
        self.compression = normalize_compression(compression)
        if not re.match(r"^[\w.-]+$", file_prefix):
            raise ConfigError(f"invalid file_prefix {file_prefix!r}")
        self.file_prefix = file_prefix
        if max_rows_per_file is not None and max_rows_per_file <= 0:
            raise ConfigError("max_rows_per_file must be positive")
        self.max_rows_per_file = max_rows_per_file
        self.keep_partition_columns = bool(keep_partition_columns)
        if not null_value or any(ch in _UNSAFE for ch in null_value):
            raise ConfigError(f"invalid null_value {null_value!r}")
        self.null_value = null_value
        self.max_partitions = int(max_partitions)

    def _clear(self, root: Path, partitions: Sequence[Path] | None) -> None:
        """Remove partition directories (all of them, or only ``partitions``)."""
        if partitions is None:
            prefix = f"{escape_value(self.partition_by[0])}="
            targets = [child for child in root.iterdir() if child.is_dir() and child.name.startswith(prefix)]
        else:
            targets = [root / relative for relative in partitions if (root / relative).is_dir()]
        for target in targets:
            shutil.rmtree(target)

    def _file_name(self, index: int, token: str | None) -> str:
        stem = f"{self.file_prefix}-{token}-{index:05d}" if token else f"{self.file_prefix}-{index:05d}"
        return stem + _extension_for(self.format) + compression_suffix(self.compression or "none")

    def write(self, table: Table, ctx: Any = None) -> WriteResult:
        table.schema.require(self.partition_by)
        root = resolve_path(self.path, ctx)
        if root.exists() and not root.is_dir():
            raise ConnectorError(f"partitioned dataset path {root} is a file", details={"path": str(root)})
        exists = root.is_dir() and any(not is_ignored_name(c.name) or c.name == DATASET_FILE for c in root.iterdir())
        if exists and self.mode == "error":
            raise ConnectorError(f"dataset already exists: {root}", details={"path": str(root)})
        if exists and self.mode == "ignore":
            return WriteResult(0, str(root), 0, {"skipped": True})
        groups = table.group_rows(self.partition_by)
        if len(groups) > self.max_partitions:
            raise ConnectorError(
                f"writing would create {len(groups)} partitions (max_partitions={self.max_partitions})",
                details={"partitions": len(groups)},
            )
        root.mkdir(parents=True, exist_ok=True)
        directories = {key: partition_dir(self.partition_by, key, self.null_value) for key in groups}
        if exists and self.mode == "overwrite":
            self._clear(root, None)
        elif exists and self.mode == "overwrite_partitions":
            self._clear(root, list(directories.values()))
        token = secrets.token_hex(4) if self.mode == "append" else None
        data_schema = table.schema if self.keep_partition_columns else table.schema.drop(self.partition_by)
        names = data_schema.names
        files: list[str] = []
        total_bytes = 0
        for key, rows in groups.items():
            check_cancelled(ctx)
            directory = root / directories[key]
            size = self.max_rows_per_file or max(len(rows), 1)
            for index, start in enumerate(range(0, len(rows), size)):
                chunk = Table(data_schema, [{n: row[n] for n in names} for row in rows[start:start + size]], validate=False)
                target = directory / self._file_name(index, token)
                options = dict(self.options)
                if self.compression is not None:
                    options.setdefault("compression", self.compression)
                result = open_sink(target, format=self.format, mode="error", **options).write(chunk, None)
                files.append(str(target.relative_to(root)))
                total_bytes += result.bytes_written or 0
        document = {
            "format": self.format,
            "partition_by": self.partition_by,
            "null_value": self.null_value,
            "schema": table.schema.to_dict(),
        }
        write_text_file(root / DATASET_FILE, json.dumps(document, indent=2) + "\n")
        record_write(ctx, self.name, len(table), bytes_written=total_bytes, files=len(files))
        return WriteResult(
            len(table),
            str(root),
            total_bytes,
            {"partitions": len(groups), "files": files, "mode": self.mode},
        )


@SOURCES.register(aliases=("hive",))
class PartitionedSource(InheritedOptions, Source):
    """Read a partitioned directory tree back into one table.

    ``format`` and ``options`` configure the per-file source (by default the
    format is taken from ``_schema.json`` or the file extensions).
    ``filters`` prunes partitions before reading: a mapping from partition
    column to an allowed value or list of values (compared as text).
    Partition columns are typed from ``_schema.json``, ``partition_types``,
    or inferred from the directory values.
    """

    name = "partitioned"

    def __init__(
        self,
        path: str | os.PathLike,
        *,
        format: str | None = None,
        options: Mapping[str, Any] | None = None,
        filters: Mapping[str, Any] | None = None,
        partition_types: Mapping[str, str] | None = None,
        infer_partition_types: bool = True,
        null_value: str | None = None,
    ) -> None:
        self.path = path
        self.format = format
        self.options = dict(options or {})
        if "path" in self.options:
            raise ConfigError("option 'path' is controlled by the partitioned source")
        self.filters = {key: _filter_values(value) for key, value in (filters or {}).items()}
        self.partition_types = {key: DataType.parse(t) for key, t in (partition_types or {}).items()}
        self.infer_partition_types = bool(infer_partition_types)
        self.null_value = null_value

    def discover(self, ctx: Any = None) -> tuple[Path, list[tuple[Path, dict[str, str | None]]], dict[str, Any] | None]:
        """Root directory, data files with their partition values, and dataset metadata."""
        root = resolve_path(self.path, ctx)
        if not root.is_dir():
            raise ConnectorError(f"partitioned dataset not found: {root}", details={"path": str(root)})
        metadata = _read_dataset_file(root)
        null = self.null_value or (metadata or {}).get("null_value") or DEFAULT_NULL
        found: list[tuple[Path, dict[str, str | None]]] = []
        keys: tuple[str, ...] | None = None
        for directory, subdirs, names in os.walk(root):
            subdirs[:] = sorted((d for d in subdirs if not d.startswith((".", "_"))), key=natural_key)
            for name in sorted(names, key=natural_key):
                if is_ignored_name(name):
                    continue
                path = Path(directory) / name
                values = parse_partition_path(path.relative_to(root), null)
                if keys is None:
                    keys = tuple(values)
                elif tuple(values) != keys:
                    raise ConnectorError(
                        f"inconsistent partition layout: {path.relative_to(root)} has {list(values)}, expected {list(keys)}",
                        details={"path": str(path)},
                    )
                if self._selected(values):
                    found.append((path, values))
        unknown = [key for key in self.filters if keys is not None and key not in keys]
        if unknown:
            raise ConfigError(f"filters name unknown partition columns: {', '.join(unknown)}", details={"available": list(keys or ())})
        return root, found, metadata

    def _selected(self, values: Mapping[str, str | None]) -> bool:
        for key, allowed in self.filters.items():
            if key in values and values[key] not in allowed:
                return False
        return True

    def _partition_fields(self, files: list[tuple[Path, dict[str, str | None]]], metadata: dict[str, Any] | None) -> list[Field]:
        recorded = Schema.from_dict(metadata["schema"]) if metadata and "schema" in metadata else None
        keys = list(files[0][1]) if files else list((metadata or {}).get("partition_by", []))
        fields = []
        for key in keys:
            if key in self.partition_types:
                fields.append(Field(key, self.partition_types[key]))
            elif recorded is not None and key in recorded:
                fields.append(recorded.field(key))
            elif self.infer_partition_types:
                fields.append(Field(key, infer_text_column([values[key] for _, values in files])))
            else:
                fields.append(Field(key, DataType.STRING))
        return fields

    def _source(self, path: Path, metadata: dict[str, Any] | None) -> Source:
        fmt = self.format or (metadata or {}).get("format") or format_from_extension(path)
        if fmt is None:
            raise ConnectorError(f"cannot determine the format of {path}; pass format=...", details={"path": str(path)})
        return open_source(path, format=fmt, **self.options)

    @staticmethod
    def _attach(table: Table, fields: list[Field], values: Mapping[str, str | None]) -> Table:
        clash = [f.name for f in fields if f.name in table.schema]
        if clash:
            table = table.drop(clash)
        typed = {f.name: f.coerce(values.get(f.name)) for f in fields}
        schema = Schema([*table.schema, *fields])
        return Table(schema, [{**row, **typed} for row in table.rows], validate=False)

    def _restore(self, table: Table, metadata: dict[str, Any] | None) -> Table:
        """Apply the column order and types recorded when the dataset was written."""
        if not metadata or "schema" not in metadata:
            return table
        recorded = Schema.from_dict(metadata["schema"])
        if set(recorded.names) != set(table.columns) or recorded == table.schema:
            return table
        return table.with_schema(recorded)

    def read(self, ctx: Any = None) -> Table:
        root, files, metadata = self.discover(ctx)
        fields = self._partition_fields(files, metadata)
        tables = []
        for path, values in files:
            check_cancelled(ctx)
            tables.append(self._attach(self._source(path, metadata).read(None), fields, values))
        if tables:
            result = self._restore(concat_tables(tables), metadata)
        elif metadata and "schema" in metadata:
            result = Table.empty(Schema.from_dict(metadata["schema"]))
        else:
            result = Table.empty(Schema(fields))
        record_read(ctx, self.name, len(result), files=len(tables))
        return result

    def iter_batches(self, batch_size: int = 10_000, ctx: Any = None) -> Iterator[Table]:
        _root, files, metadata = self.discover(ctx)
        fields = self._partition_fields(files, metadata)
        for path, values in files:
            for batch in self._source(path, metadata).iter_batches(batch_size, None):
                check_cancelled(ctx)
                record_read(ctx, self.name, len(batch))
                yield self._restore(self._attach(batch, fields, values), metadata)

    def partitions(self, ctx: Any = None) -> list[dict[str, str | None]]:
        """Distinct partition value combinations (after filtering)."""
        _root, files, _metadata = self.discover(ctx)
        seen: list[dict[str, str | None]] = []
        for _path, values in files:
            if values not in seen:
                seen.append(values)
        return seen


def _filter_values(value: Any) -> set[str | None]:
    values = value if isinstance(value, (list, tuple, set, frozenset)) else [value]
    return {None if v is None else _TEXT.format(v) for v in values}
