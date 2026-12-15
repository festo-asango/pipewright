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
