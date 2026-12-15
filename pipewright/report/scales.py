"""Scales, "nice" axis ticks and histogram binning shared by every chart backend.

Tick selection follows Heckbert's *nice numbers* method: the step between
ticks is 1, 2, 2.5 or 5 times a power of ten, and the domain is widened to
the nearest multiples of the step so axes start and end on round values.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any, Iterable, Sequence

from ..core.errors import ConfigError
from ..core.types import is_null
from .numfmt import decimals_for_step, format_compact, format_number

NICE_FRACTIONS = (1.0, 2.0, 2.5, 5.0, 10.0)


def nice_number(value: float, *, round_result: bool = True) -> float:
    """Closest "nice" number (1, 2, 2.5, 5 x 10^k) to ``value``.

    With ``round_result=False`` the smallest nice number not below
    ``value`` is returned instead, which is what range computation needs.
    """
    if value <= 0 or not math.isfinite(value):
        raise ConfigError("nice_number needs a positive finite value", details={"value": value})
    exponent = math.floor(math.log10(value))
    power = 10.0**exponent
    fraction = value / power
    if round_result:
        thresholds = ((1.5, 1.0), (2.25, 2.0), (3.5, 2.5), (7.5, 5.0))
        nice = next((n for limit, n in thresholds if fraction < limit), 10.0)
    else:
        nice = next((n for n in NICE_FRACTIONS if fraction <= n + 1e-12), 10.0)
    return nice * power


def _clean(value: float, step: float) -> float:
    """Remove floating point noise such as 0.30000000000000004."""
    decimals = decimals_for_step(step, extra=2)
    cleaned = round(value, decimals)
    return 0.0 if cleaned == 0 else cleaned


@dataclasses.dataclass(frozen=True)
class Ticks:
    """Evenly spaced axis ticks over a widened ("nice") domain."""

    start: float
    stop: float
    step: float

    @property
    def values(self) -> list[float]:
        count = int(round((self.stop - self.start) / self.step))
        return [_clean(self.start + i * self.step, self.step) for i in range(count + 1)]

    def labels(self, *, compact: bool = False) -> list[str]:
        """Tick labels with just enough decimals to tell neighbours apart."""
        decimals = decimals_for_step(self.step)
        if compact and max(abs(self.start), abs(self.stop)) >= 10_000:
            return [format_compact(v, 1) for v in self.values]
        return [format_number(v, decimals) for v in self.values]


def nice_ticks(low: float, high: float, max_ticks: int = 6, *, include_zero: bool = False) -> Ticks:
    """Choose at most ``max_ticks`` nice ticks covering ``[low, high]``."""
    if max_ticks < 2:
        raise ConfigError("max_ticks must be at least 2", details={"max_ticks": max_ticks})
    if not (math.isfinite(low) and math.isfinite(high)):
        raise ConfigError("tick range must be finite", details={"low": low, "high": high})
    if low > high:
        low, high = high, low
    if include_zero:
        low, high = min(low, 0.0), max(high, 0.0)
    if low == high:
        pad = abs(low) * 0.1 or 1.0
        low, high = low - pad, high + pad
        if include_zero and low < 0 <= low + pad:
            low = 0.0
    span = nice_number(high - low, round_result=False)
    step = nice_number(span / (max_ticks - 1))
    start = math.floor(low / step + 1e-9) * step
    stop = math.ceil(high / step - 1e-9) * step
    while round((stop - start) / step) + 1 > max_ticks:
        step = nice_number(step * 1.01, round_result=False)
        start = math.floor(low / step + 1e-9) * step
        stop = math.ceil(high / step - 1e-9) * step
    return Ticks(_clean(start, step), _clean(stop, step), step)


class LinearScale:
    """Map a numeric domain linearly onto an output range (pixels or cells)."""

    def __init__(self, domain: tuple[float, float], output: tuple[float, float], *, clamp: bool = False) -> None:
        low, high = domain
        if low == high:
            low, high = low - 1, high + 1
        self.domain = (float(low), float(high))
        self.range = (float(output[0]), float(output[1]))
        self.clamp = clamp

    @classmethod
    def nice(
        cls, values: Iterable[float], output: tuple[float, float], *, max_ticks: int = 6, include_zero: bool = False
    ) -> tuple["LinearScale", Ticks]:
        """Scale whose domain is widened to nice tick bounds around ``values``."""
        finite = [float(v) for v in values if not is_null(v) and math.isfinite(float(v))]
        if not finite:
            finite = [0.0, 1.0]
        ticks = nice_ticks(min(finite), max(finite), max_ticks, include_zero=include_zero)
        return cls((ticks.start, ticks.stop), output), ticks

    def __call__(self, value: float) -> float:
        d0, d1 = self.domain
        r0, r1 = self.range
        t = (float(value) - d0) / (d1 - d0)
        if self.clamp:
            t = min(1.0, max(0.0, t))
        return r0 + t * (r1 - r0)


class BandScale:
    """Evenly spaced bands for categorical axes (bar charts).

    ``padding`` is the fraction of each step left empty between bands and
    ``outer`` the fraction of a step kept free at both ends.
    """

    def __init__(self, categories: Sequence[Any], output: tuple[float, float], *, padding: float = 0.2, outer: float = 0.1) -> None:
        if not 0 <= padding < 1:
            raise ConfigError("band padding must be in [0, 1)", details={"padding": padding})
        self.categories = list(categories)
        self.index = {self._key(c): i for i, c in enumerate(self.categories)}
        start, stop = output
        count = max(len(self.categories), 1)
        self.step = (stop - start) / (count + 2 * outer - padding) if count else 0.0
        self.bandwidth = self.step * (1 - padding)
        self.start = start + self.step * outer

    @staticmethod
    def _key(category: Any) -> Any:
        return category if isinstance(category, (str, int, float)) else repr(category)

    def __call__(self, category: Any) -> float:
        """Start position of the band for ``category``."""
        try:
            position = self.index[self._key(category)]
        except KeyError:
            raise ConfigError(f"unknown category {category!r}") from None
        return self.start + position * self.step

    def center(self, category: Any) -> float:
        return self(category) + self.bandwidth / 2


@dataclasses.dataclass(frozen=True)
class Bin:
    """Half-open histogram bin ``[low, high)`` (the last bin also includes ``high``)."""

    low: float
    high: float
    count: int

    def label(self, decimals: int | None = None) -> str:
        places = decimals if decimals is not None else decimals_for_step(self.high - self.low)
        return f"{format_number(self.low, places)}–{format_number(self.high, places)}"


def bin_count(values: Sequence[float], rule: str = "auto") -> int:
    """Number of histogram bins by Sturges' rule, Freedman-Diaconis, or ``auto`` (the larger)."""
    n = len(values)
    if n < 2:
        return 1
    sturges = math.ceil(math.log2(n)) + 1
    if rule == "sturges":
        return sturges
    ordered = sorted(values)
    q1 = _quantile(ordered, 0.25)
    q3 = _quantile(ordered, 0.75)
    spread = ordered[-1] - ordered[0]
    fd = sturges
    if q3 > q1 and spread > 0:
        width = 2 * (q3 - q1) / n ** (1 / 3)
        fd = math.ceil(spread / width)
    if rule in ("fd", "freedman-diaconis"):
        return max(1, fd)
    if rule == "auto":
        return max(1, min(max(sturges, fd), 50))
    raise ConfigError(f"unknown binning rule {rule!r}; expected auto, sturges or fd")


def _quantile(ordered: Sequence[float], q: float) -> float:
    position = q * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def histogram_bins(
    values: Iterable[Any],
    bins: int | str = "auto",
    *,
    value_range: tuple[float, float] | None = None,
    nice: bool = True,
) -> list[Bin]:
    """Count numeric ``values`` into equal-width bins.

    Nulls and non-finite values are ignored.  With ``nice`` the bin edges
    are snapped to round numbers (so the actual number of bins may differ
    slightly from the request).  Values outside ``value_range`` are dropped.
    """
    numbers = [float(v) for v in values if not is_null(v) and not isinstance(v, bool) and math.isfinite(float(v))]
    if value_range is not None:
        low, high = value_range
        if low >= high:
            raise ConfigError("histogram range must have low < high", details={"range": value_range})
        numbers = [v for v in numbers if low <= v <= high]
    elif numbers:
        low, high = min(numbers), max(numbers)
    else:
        return []
    count = bins if isinstance(bins, int) else bin_count(numbers, bins)
    if count < 1:
        raise ConfigError("number of bins must be at least 1", details={"bins": bins})
    if low == high:
        return [Bin(low - 0.5, high + 0.5, len(numbers))]
    if nice and value_range is None:
        step = nice_number((high - low) / count)
        low = math.floor(low / step + 1e-9) * step
        high = math.ceil(high / step - 1e-9) * step
        count = max(1, int(round((high - low) / step)))
    width = (high - low) / count
    counts = [0] * count
    for value in numbers:
        index = int((value - low) / width)
        counts[min(max(index, 0), count - 1)] += 1
    return [Bin(_clean(low + i * width, width), _clean(low + (i + 1) * width, width), c) for i, c in enumerate(counts)]
