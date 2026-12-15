"""Computed columns."""

from __future__ import annotations

import dataclasses
from typing import Any, Mapping

from ..core.errors import TransformError, TypeCoercionError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType, coerce
from .base import TableTransform, infer_dtype, parse_dtype
from .exprs import RowExpr, resolve
