"""Backend-neutral chart specifications.

A :class:`ChartSpec` describes *what* to draw (kind, series, categories,
labels); the ASCII and SVG backends decide *how*.  Specs are plain data:
they validate on construction, serialise with :meth:`ChartSpec.to_dict`
and can be rebuilt with :meth:`ChartSpec.from_dict`, which is what the JSON
renderer relies on.
"""

from __future__ import annotations

import dataclasses
import decimal
import math
from typing import Any, Iterable, Mapping, Sequence

from ..core.errors import ConfigError
from ..core.table import Table
from ..core.types import is_null

CHART_KINDS = ("bar", "line", "scatter", "histogram", "pie", "sparkline")


def _number(value: Any, *, where: str) -> float | None:
    if is_null(value):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, decimal.Decimal)):
        raise ConfigError(f"{where}: expected a number, got {value!r}")
    number = float(value)
    if math.isinf(number):
        raise ConfigError(f"{where}: infinite values cannot be charted")
    return number


@dataclasses.dataclass
class Series:
    """A named sequence of values; ``xs`` holds numeric x positions for scatter and line charts."""

    name: str
    values: list[float | None]
    xs: list[float] | None = None
    color: str | None = None

    def __post_init__(self) -> None:
        self.values = [_number(v, where=f"series {self.name!r}") for v in self.values]
        if self.xs is not None:
            xs = [_number(x, where=f"series {self.name!r} x") for x in self.xs]
            if any(x is None for x in xs):
                raise ConfigError(f"series {self.name!r} has missing x values")
            if len(xs) != len(self.values):
                raise ConfigError(
                    f"series {self.name!r} has {len(xs)} x values for {len(self.values)} y values",
                )
            self.xs = [float(x) for x in xs if x is not None]

    @property
    def finite(self) -> list[float]:
        """Values without gaps."""
        return [v for v in self.values if v is not None]

    def points(self) -> list[tuple[float, float]]:
        """``(x, y)`` pairs, using the index as x when ``xs`` is absent; gaps are skipped."""
        xs = self.xs if self.xs is not None else [float(i) for i in range(len(self.values))]
        return [(x, y) for x, y in zip(xs, self.values) if y is not None]

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "values": list(self.values)}
        if self.xs is not None:
            data["xs"] = list(self.xs)
        if self.color:
            data["color"] = self.color
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Series":
        try:
            return cls(str(data["name"]), list(data["values"]), data.get("xs"), data.get("color"))
        except KeyError as exc:
            raise ConfigError(f"series definition is missing {exc.args[0]!r}") from None
