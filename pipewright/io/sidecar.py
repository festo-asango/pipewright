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
