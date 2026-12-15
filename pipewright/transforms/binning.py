"""Discretising numeric columns into bins."""

from __future__ import annotations

import bisect
import math
from typing import Any, Sequence

from ..core.aggregates import percentile
from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table
from ..core.types import NUMERIC_TYPES, DataType, is_null
from .base import TableTransform, check_choice, check_int
from .columns import require_dtype


def equal_width_edges(values: Sequence[float], bins: int) -> list[float]:
    """``bins + 1`` evenly spaced edges spanning the values."""
    low, high = min(values), max(values)
    if low == high:
        return [low, high]
    step = (high - low) / bins
    return [low + i * step for i in range(bins)] + [high]


def quantile_edges(values: Sequence[float], bins: int) -> list[float]:
    """Edges at the ``1/bins`` quantiles; duplicate edges are merged."""
    edges = [percentile(values, i / bins) for i in range(bins + 1)]
    unique: list[float] = []
    for edge in edges:
        if edge is not None and (not unique or edge > unique[-1]):
            unique.append(edge)
    return unique if len(unique) > 1 else [min(values), max(values)]
