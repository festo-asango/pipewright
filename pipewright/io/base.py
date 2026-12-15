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
