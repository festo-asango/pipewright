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


@dataclasses.dataclass(frozen=True)
class Anomaly:
    """A value outside its baseline band."""

    index: int
    value: float
    score: float
    lower: float
    upper: float
    method: str

    @property
    def direction(self) -> str:
        return "high" if self.value > self.upper else "low"

    def to_dict(self) -> dict[str, Any]:
        score = self.score if math.isfinite(self.score) else str(self.score)
        return {"index": self.index, "value": self.value, "score": score, "lower": self.lower,
                "upper": self.upper, "method": self.method, "direction": self.direction}


class AnomalyDetector:
    """Judges values against a history using z-scores, MAD or IQR fences.

    ``window`` limits the history to the most recent values; fewer than
    ``min_history`` values never produce a verdict.
    """

    def __init__(
        self,
        method: str = "zscore",
        threshold: float | None = None,
        *,
        window: int | None = None,
        min_history: int = 5,
    ) -> None:
        if method not in DEFAULT_THRESHOLDS:
            raise ConfigError(f"anomaly method must be one of {', '.join(DEFAULT_THRESHOLDS)}, got {method!r}")
        self.method = method
        self.threshold = DEFAULT_THRESHOLDS[method] if threshold is None else float(threshold)
        if self.threshold <= 0:
            raise ConfigError("anomaly threshold must be positive", details={"threshold": threshold})
        if window is not None and window < 2:
            raise ConfigError("anomaly window must hold at least 2 values")
        if min_history < 2:
            raise ConfigError("anomaly min_history must be at least 2")
        self.window = window
        self.min_history = min_history

    def baseline(self, history: Sequence[Any]) -> Baseline | None:
        """Band of normal values for ``history``, or ``None`` if it is too short."""
        values = finite_values(history)
        if self.window is not None:
            values = values[-self.window:]
        if len(values) < self.min_history:
            return None
        if self.method == "zscore":
            summary = stats.moments(values)
            assert summary is not None
            center, spread = summary.mean, summary.std
            low, high = center - self.threshold * spread, center + self.threshold * spread
        elif self.method == "mad":
            center = stats.median(values)
            spread = stats.mad(values)
            assert center is not None and spread is not None
            if spread == 0:
                # More than half the history is identical; fall back to the mean
                # absolute deviation (scaled to the same units) so a single
                # differing value is not automatically an outlier.
                spread = math.fsum(abs(v - center) for v in values) / len(values) * 1.2533 * _MAD_SCALE
            reach = self.threshold * spread / _MAD_SCALE
            low, high = center - reach, center + reach
        else:
            quartiles = stats.iqr(values)
            assert quartiles is not None
            q1, q3, spread = quartiles
            center = (q1 + q3) / 2
            low, high = q1 - self.threshold * spread, q3 + self.threshold * spread
        return Baseline(self.method, center, spread, low, high, len(values))

    def check(self, history: Sequence[Any], value: Any, *, index: int = -1) -> Anomaly | None:
        """Anomaly if ``value`` falls outside the band of ``history``."""
        number = as_float(value)
        band = self.baseline(history)
        if number is None or band is None or band.contains(number):
            return None
        return Anomaly(index, number, band.score(number), band.lower, band.upper, self.method)

    def detect(self, series: Sequence[Any], *, rolling: bool = True) -> list[Anomaly]:
        """Anomalies in ``series``.

        With ``rolling`` each value is judged against the values before it
        (what a scheduled pipeline sees); otherwise every value is judged
        against the whole series.
        """
        values = [as_float(v) for v in series]
        found: list[Anomaly] = []
        if not rolling:
            band = self.baseline([v for v in values if v is not None])
            if band is None:
                return []
            for index, number in enumerate(values):
                if number is not None and not band.contains(number):
                    found.append(Anomaly(index, number, band.score(number), band.lower, band.upper, self.method))
            return found
        history: list[float] = []
        for index, number in enumerate(values):
            if number is None:
                continue
            anomaly = self.check(history, number, index=index)
            if anomaly is not None:
                found.append(anomaly)
            history.append(number)
        return found


def zscore_anomalies(values: Sequence[Any], threshold: float = 3.0, *, rolling: bool = False) -> list[Anomaly]:
    return AnomalyDetector("zscore", threshold, min_history=2).detect(values, rolling=rolling)


def iqr_anomalies(values: Sequence[Any], k: float = 1.5, *, rolling: bool = False) -> list[Anomaly]:
    return AnomalyDetector("iqr", k, min_history=2).detect(values, rolling=rolling)
