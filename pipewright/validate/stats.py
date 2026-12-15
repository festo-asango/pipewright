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


def iqr(values: Iterable[float]) -> tuple[float, float, float] | None:
    """``(q1, q3, q3 - q1)`` or ``None`` for an empty sample."""
    ordered = sorted(values)
    if not ordered:
        return None
    q1 = quantile_sorted(ordered, 0.25)
    q3 = quantile_sorted(ordered, 0.75)
    assert q1 is not None and q3 is not None
    return q1, q3, q3 - q1


def equal_width_edges(low: float, high: float, bins: int) -> list[float]:
    """``bins + 1`` edges splitting ``[low, high]`` evenly (one unit-wide bin if ``low == high``)."""
    if bins < 1:
        raise ValueError("number of bins must be positive")
    if high < low:
        raise ValueError("histogram range is empty")
    if high == low:
        return [low - 0.5, high + 0.5]
    width = (high - low) / bins
    return [low + width * i for i in range(bins)] + [high]


def quantile_edges(values: Iterable[float], bins: int) -> list[float]:
    """Edges at evenly spaced quantiles, de-duplicated (fewer bins for discrete data)."""
    ordered = sorted(values)
    if not ordered:
        return []
    edges = [quantile_sorted(ordered, i / bins) for i in range(bins + 1)]
    unique: list[float] = []
    for edge in edges:
        assert edge is not None
        if not unique or edge > unique[-1]:
            unique.append(edge)
    if len(unique) == 1:
        unique = [unique[0] - 0.5, unique[0] + 0.5]
    return unique


def bin_index(value: float, edges: Sequence[float], *, clamp: bool = True) -> int | None:
    """Index of the bin containing ``value``; out-of-range values go to the edge bins if ``clamp``."""
    last = len(edges) - 2
    if value < edges[0]:
        return 0 if clamp else None
    if value >= edges[-1]:
        return last if clamp or value == edges[-1] else None
    lo, hi = 0, last
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if edges[mid] <= value:
            lo = mid
        else:
            hi = mid - 1
    return lo


def bin_counts(values: Iterable[float], edges: Sequence[float], *, clamp: bool = True) -> list[int]:
    counts = [0] * (len(edges) - 1)
    for value in values:
        index = bin_index(value, edges, clamp=clamp)
        if index is not None:
            counts[index] += 1
    return counts


def histogram(values: Sequence[float], bins: int = 10, *, value_range: tuple[float, float] | None = None) -> list[Bin]:
    """Equal-width histogram of finite ``values``."""
    finite = [v for v in values if math.isfinite(v)]
    if not finite:
        return []
    low, high = value_range if value_range is not None else (min(finite), max(finite))
    edges = equal_width_edges(low, high, bins if high > low else 1)
    counts = bin_counts(finite, edges, clamp=value_range is None)
    return [Bin(edges[i], edges[i + 1], counts[i]) for i in range(len(counts))]


def length_stats(texts: Iterable[str]) -> dict[str, float] | None:
    """Minimum, maximum and mean length of strings."""
    lengths = [len(t) for t in texts]
    if not lengths:
        return None
    return {"min": min(lengths), "max": max(lengths), "mean": sum(lengths) / len(lengths)}


def proportions(counts: Sequence[int]) -> list[float]:
    total = sum(counts)
    return [c / total for c in counts] if total else [0.0 for _ in counts]


def systematic_sample(values: Sequence[Any], size: int) -> list[Any]:
    """Deterministic evenly spaced sample of at most ``size`` items."""
    if size <= 0 or len(values) <= size:
        return list(values)
    step = len(values) / size
    return [values[int(i * step)] for i in range(size)]
