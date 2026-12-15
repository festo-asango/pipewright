"""Small numeric toolkit for profiling and drift detection.

Everything works on plain lists of floats; callers filter nulls and
non-numeric values first (see :func:`pipewright.validate.values.numeric_values`).
Quantiles use linear interpolation between closest ranks, matching
:func:`pipewright.core.aggregates.percentile`.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any, Iterable, Sequence


@dataclasses.dataclass(frozen=True)
class Bin:
    """Histogram bin ``[lower, upper)``; the last bin of a histogram also includes ``upper``."""

    lower: float
    upper: float
    count: int

    def to_dict(self) -> dict[str, Any]:
        return {"lower": self.lower, "upper": self.upper, "count": self.count}

    @classmethod
    def from_dict(cls, data: Any) -> "Bin":
        if isinstance(data, (list, tuple)):
            lower, upper, count = data
            return cls(float(lower), float(upper), int(count))
        return cls(float(data["lower"]), float(data["upper"]), int(data["count"]))


@dataclasses.dataclass(frozen=True)
class Moments:
    """Count, mean, population/sample spread and shape of a sample."""

    count: int
    mean: float
    variance: float
    std: float
    skewness: float | None
    kurtosis: float | None


def quantile_sorted(ordered: Sequence[float], q: float) -> float | None:
    """Quantile ``q`` in ``[0, 1]`` of an already sorted sequence."""
    if not ordered:
        return None
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"quantile must be between 0 and 1, got {q}")
    position = q * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def quantiles(values: Iterable[float], qs: Sequence[float]) -> dict[float, float | None]:
    """Several quantiles at once (sorting the data a single time)."""
    ordered = sorted(values)
    return {q: quantile_sorted(ordered, q) for q in qs}


def moments(values: Sequence[float]) -> Moments | None:
    """Mean, sample variance and standard deviation, skewness and excess kurtosis."""
    n = len(values)
    if n == 0:
        return None
    mean = math.fsum(values) / n
    deviations = [v - mean for v in values]
    m2 = math.fsum(d * d for d in deviations)
    variance = m2 / (n - 1) if n > 1 else 0.0
    std = math.sqrt(variance)
    skewness = kurtosis = None
    population_var = m2 / n
    if n > 2 and population_var > 0:
        m3 = math.fsum(d ** 3 for d in deviations) / n
        m4 = math.fsum(d ** 4 for d in deviations) / n
        skewness = m3 / population_var ** 1.5
        kurtosis = m4 / population_var ** 2 - 3.0
    return Moments(n, mean, variance, std, skewness, kurtosis)


def median(values: Iterable[float]) -> float | None:
    return quantile_sorted(sorted(values), 0.5)


def mad(values: Sequence[float]) -> float | None:
    """Median absolute deviation (unscaled)."""
    center = median(values)
    if center is None:
        return None
    return median(abs(v - center) for v in values)
