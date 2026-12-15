"""Anomaly detection over the history of a metric.

Pipelines produce the same metrics run after run: row counts, null ratios,
sums of amounts.  :class:`AnomalyDetector` judges a new value against the
previous ones with one of three methods:

``zscore``  distance from the mean in standard deviations (default limit 3)
``mad``     robust z-score from the median absolute deviation (default 3.5)
``iqr``     Tukey fences ``[q1 - k*IQR, q3 + k*IQR]`` (default ``k = 1.5``)

:class:`MetricHistory` stores metric values between runs (as JSON) and can
record every numeric observation of a :class:`ValidationReport`.  The
``anomaly`` rule ties both together inside a validation suite.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core.aggregates import make_accumulator
from ..core.errors import ConfigError
from ..core.registry import AGGREGATES
from ..core.table import Table
from . import stats
from .report import ValidationReport
from .rule import CheckResult, Rule, register_rule
from .values import as_float, finite_values, resolve_columns

DEFAULT_THRESHOLDS = {"zscore": 3.0, "mad": 3.5, "iqr": 1.5}
_MAD_SCALE = 0.6745


@dataclasses.dataclass(frozen=True)
class Baseline:
    """Acceptable band derived from a history."""

    method: str
    center: float
    spread: float
    lower: float
    upper: float
    n: int

    def contains(self, value: float) -> bool:
        return self.lower <= value <= self.upper

    def score(self, value: float) -> float:
        """Signed distance from the centre in units of spread (``inf`` for a zero spread)."""
        if self.spread == 0:
            return 0.0 if value == self.center else math.copysign(math.inf, value - self.center)
        if self.method == "mad":
            return _MAD_SCALE * (value - self.center) / self.spread
        return (value - self.center) / self.spread
