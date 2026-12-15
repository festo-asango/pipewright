"""In-pipeline assertions that stop a run when data looks wrong."""

from __future__ import annotations

from typing import Any

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Schema
from ..core.table import Table
from .base import TableTransform, check_fraction, check_int
from .exprs import resolve
