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


class MetricHistory:
    """Time-stamped metric values, persisted as JSON between runs."""

    def __init__(self, data: Mapping[str, Sequence[Sequence[Any]]] | None = None, *, max_points: int = 1000) -> None:
        self.max_points = max_points
        self._series: dict[str, list[tuple[str, float]]] = {}
        for metric, points in (data or {}).items():
            for stamp, value in points:
                self._append(metric, str(stamp), float(value))

    def _append(self, metric: str, stamp: str, value: float) -> None:
        series = self._series.setdefault(metric, [])
        series.append((stamp, value))
        if len(series) > self.max_points:
            del series[: len(series) - self.max_points]

    def record(self, metric: str, value: Any, *, at: _dt.datetime | None = None) -> None:
        number = as_float(value)
        if number is None:
            raise ConfigError(f"metric {metric!r} value must be numeric, got {value!r}")
        moment = at or _dt.datetime.now(tz=_dt.timezone.utc)
        self._append(metric, moment.isoformat(), number)

    def record_report(self, report: ValidationReport, *, at: _dt.datetime | None = None, prefix: str = "") -> int:
        """Record every numeric ``observed`` value of a report under ``prefix + rule_id``."""
        moment = at or report.started_at
        recorded = 0
        for result in report.results:
            if result.errored:
                continue
            number = as_float(result.observed)
            if number is not None:
                self.record(prefix + result.rule_id, number, at=moment)
                recorded += 1
        return recorded

    def check_report(
        self, report: ValidationReport, detector: AnomalyDetector | None = None, *, prefix: str = ""
    ) -> dict[str, Anomaly]:
        """Anomalous ``observed`` values of ``report`` compared with the recorded history.

        Call this before :meth:`record_report` so a run is not judged against
        itself.  Returns a mapping of metric name to anomaly.
        """
        detector = detector or AnomalyDetector()
        found: dict[str, Anomaly] = {}
        for result in report.results:
            number = None if result.errored else as_float(result.observed)
            if number is None:
                continue
            metric = prefix + result.rule_id
            anomaly = self.check(metric, number, detector)
            if anomaly is not None:
                found[metric] = anomaly
        return found

    def values(self, metric: str) -> list[float]:
        return [value for _, value in self._series.get(metric, [])]

    def metrics(self) -> list[str]:
        return sorted(self._series)

    def check(self, metric: str, value: Any, detector: AnomalyDetector | None = None) -> Anomaly | None:
        """Judge a new value of ``metric`` against its recorded history."""
        detector = detector or AnomalyDetector()
        return detector.check(self.values(metric), value, index=len(self.values(metric)))

    def to_dict(self) -> dict[str, list[list[Any]]]:
        return {metric: [[stamp, value] for stamp, value in points] for metric, points in self._series.items()}

    def save(self, path: str | os.PathLike[str]) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")
        os.replace(tmp, target)

    @classmethod
    def load(cls, path: str | os.PathLike[str], *, missing_ok: bool = True) -> "MetricHistory":
        source = Path(path)
        if not source.exists():
            if missing_ok:
                return cls()
            raise ConfigError(f"metric history not found: {source}", details={"path": str(source)})
        try:
            return cls(json.loads(source.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise ConfigError(f"invalid metric history in {source}: {exc}") from exc


@register_rule("anomaly", aliases=("metric_anomaly", "outlier"))
class AnomalyRule(Rule):
    """A column statistic (or the row count) is not anomalous given its history.

    ``history`` is a list of earlier values of the same metric.  Without
    ``column`` the metric is the number of selected rows.  Too short a
    history passes with a note, so the rule can be deployed before enough
    runs have accumulated.
    """

    name = "anomaly"
    scope = "table"

    def __init__(
        self,
        column: str | None = None,
        *,
        history: Sequence[float],
        stat: str = "sum",
        method: str = "zscore",
        threshold: float | None = None,
        window: int | None = None,
        min_history: int = 5,
        **common: Any,
    ) -> None:
        if isinstance(history, (str, bytes)) or not isinstance(history, Sequence):
            raise ConfigError("anomaly: 'history' must be a list of numbers")
        if column is not None and stat not in AGGREGATES:
            raise ConfigError(f"anomaly: unknown statistic {stat!r}", details={"stat": stat})
        self._columns = resolve_columns(column, None, rule=self.name, required=False)
        self.history = list(history)
        self.stat = stat
        self.method = method
        self.threshold = threshold
        self.window = window
        self.min_history = min_history
        self._detector = AnomalyDetector(method, threshold, window=window, min_history=min_history)
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def measure(self, table: Table, indices: Sequence[int]) -> float | None:
        if not self._columns:
            return float(len(indices))
        accumulator = make_accumulator(self.stat)
        rows = table.rows
        for index in indices:
            accumulator.add(rows[index][self._columns[0]])
        return as_float(accumulator.result())

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        label = f"{self.stat} of {self._columns[0]}" if self._columns else "row count"
        value = self.measure(table, indices)
        band = self._detector.baseline(self.history)
        if value is None:
            return self.make_result(False, f"{label} is undefined", checked_count=len(indices))
        if band is None:
            return self.make_result(True, f"{label} is {value:g}; history too short to judge ({len(self.history)} values)",
                                    observed=value, checked_count=len(indices))
        expected = f"[{band.lower:.6g}, {band.upper:.6g}]"
        passed = band.contains(value)
        score = band.score(value)
        message = f"{label} is {value:g}, {'within' if passed else 'outside'} the {self.method} band {expected}"
        return self.make_result(passed, message, observed=value, expected=expected, checked_count=len(indices),
                                failing_count=0 if passed else 1,
                                details={"score": score if math.isfinite(score) else str(score), "history": band.n})
