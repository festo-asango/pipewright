"""Value lookups through a dictionary or a reference table."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, infer_type, is_null
from .base import MultiTableTransform, TableTransform, as_list, check_choice, incr_metric

_ON_MISSING = ("default", "keep", "null", "error")
