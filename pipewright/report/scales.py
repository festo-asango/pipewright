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
