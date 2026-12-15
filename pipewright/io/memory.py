"""In-process sources and sinks.

:class:`MemorySource` serves rows or a :class:`Table` held in memory and
:class:`MemorySink` collects the tables written to it.  Sinks configured with
a ``key`` publish into a process-wide store that a ``memory`` source with the
same key reads back, which lets pipelines hand data between steps (and tests
inspect results) without touching the file system.  :class:`InlineSource`
takes rows directly from configuration, coercing the strings TOML and JSON
configs tend to contain.
"""

from __future__ import annotations

import threading
from typing import Any, ClassVar, Iterator, Mapping, Sequence

from ..core.errors import ConfigError, ConnectorError
from ..core.interfaces import Sink, Source, WriteResult
from ..core.registry import SINKS, SOURCES
from ..core.schema import Schema
from ..core.table import Table
from .base import InheritedOptions, concat_tables, record_read, record_write
from .sidecar import parse_schema
from .values import coerce_rows
