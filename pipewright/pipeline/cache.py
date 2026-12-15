"""Content-addressed cache of step outputs.

The key of a step execution is a :func:`~pipewright.core.ids.stable_hash`
over the step's kind, component, resolved options, function identity (for
Python function steps) and the fingerprints of its input tables.  Source
steps additionally fingerprint the size and modification time of local files
named by ``path``-like options, so editing an input file invalidates the
cached read.

Each entry is a directory ``<cache_dir>/<key[:2]>/<key>/`` holding the
table (see :mod:`.serialize`) and ``meta.json`` with the step id, creation
and last access time.
"""

from __future__ import annotations

import dataclasses
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..core.errors import PipelineError
from ..core.ids import stable_hash
from ..core.table import Table
from .serialize import directory_size, read_json, read_table, table_fingerprint, write_json, write_table
from .step import Step

CACHE_FORMAT_VERSION = 1
META_FILE = "meta.json"
PATH_OPTIONS = ("path", "paths", "file", "files", "filename", "database", "db")
