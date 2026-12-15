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
