"""Top-N rows overall or per group."""

from __future__ import annotations

from typing import Any, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType
from .base import TableTransform, as_list, check_int
from .sort import parse_sort_keys, sort_key_function
