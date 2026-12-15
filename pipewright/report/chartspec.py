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


@dataclasses.dataclass
class ChartSpec:
    """Everything a backend needs to draw one chart.

    ``categories`` label the x positions of bar and line charts and the
    slices of a pie.  ``value_format`` is a column format spec (for example
    ``"percent:0"``) used for value labels and the value axis.
    """

    kind: str
    series: list[Series]
    categories: list[str] = dataclasses.field(default_factory=list)
    title: str = ""
    description: str = ""
    x_label: str = ""
    y_label: str = ""
    stacked: bool = False
    horizontal: bool = False
    donut: bool = False
    bins: int | str = "auto"
    width: int | None = None
    height: int | None = None
    value_format: str | None = None

    def __post_init__(self) -> None:
        self.kind = self.kind.lower()
        if self.kind not in CHART_KINDS:
            raise ConfigError(f"unknown chart kind {self.kind!r}", details={"available": list(CHART_KINDS)})
        self.series = [s if isinstance(s, Series) else Series.from_dict(s) for s in self.series]
        self.categories = [str(c) for c in self.categories]
        if not self.series:
            raise ConfigError(f"{self.kind} chart needs at least one series")
        names = [s.name for s in self.series]
        if len(set(names)) != len(names):
            raise ConfigError("series names must be unique", details={"series": names})
        for size, label in ((self.width, "width"), (self.height, "height")):
            if size is not None and size < 1:
                raise ConfigError(f"chart {label} must be positive", details={label: size})
        getattr(self, f"_check_{self.kind}")()

    def _check_categorical(self) -> None:
        for series in self.series:
            if self.categories and len(series.values) != len(self.categories):
                raise ConfigError(
                    f"series {series.name!r} has {len(series.values)} values for {len(self.categories)} categories"
                )

    def _check_bar(self) -> None:
        self._check_categorical()
        if not self.categories:
            self.categories = [str(i + 1) for i in range(len(self.series[0].values))]
            self._check_categorical()
        if self.stacked and any(v is not None and v < 0 for s in self.series for v in s.values):
            raise ConfigError("stacked bar charts do not support negative values")

    def _check_line(self) -> None:
        if all(s.xs is not None for s in self.series):
            return
        self._check_categorical()

    def _check_scatter(self) -> None:
        for series in self.series:
            if series.xs is None:
                raise ConfigError(f"scatter series {series.name!r} needs x values")

    def _check_histogram(self) -> None:
        if isinstance(self.bins, int) and self.bins < 1:
            raise ConfigError("histogram needs at least one bin", details={"bins": self.bins})

    def _check_pie(self) -> None:
        if len(self.series) != 1:
            raise ConfigError("pie charts take exactly one series")
        self._check_categorical()
        values = self.series[0].values
        if any(v is not None and v < 0 for v in values):
            raise ConfigError("pie charts cannot show negative values")
        if not any(v for v in values):
            raise ConfigError("pie chart values sum to zero")

    def _check_sparkline(self) -> None:
        if len(self.series) != 1:
            raise ConfigError("sparklines take exactly one series")

    @property
    def all_values(self) -> list[float]:
        """Every non-missing value of every series."""
        return [v for s in self.series for v in s.finite]

    def stack_totals(self) -> list[float]:
        """Per-category sum of all series (bars stacked on top of each other)."""
        width = max((len(s.values) for s in self.series), default=0)
        return [sum((s.values[i] or 0.0) for s in self.series if i < len(s.values)) for i in range(width)]

    def value_range(self) -> tuple[float, float]:
        """Smallest and largest value the value axis must show."""
        values = self.stack_totals() if self.stacked else self.all_values
        if self.kind == "bar":
            values = list(values) + [0.0]
        if not values:
            return (0.0, 1.0)
        return (min(values), max(values))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "series": [s.to_dict() for s in self.series]}
        for field in dataclasses.fields(self)[2:]:
            value = getattr(self, field.name)
            if value != (field.default if field.default is not dataclasses.MISSING else []):
                data[field.name] = value
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ChartSpec":
        options = dict(data)
        if "kind" not in options or "series" not in options:
            raise ConfigError("chart definition needs 'kind' and 'series'")
        known = set(cls.__dataclass_fields__)
        unknown = sorted(set(options) - known)
        if unknown:
            raise ConfigError(f"unknown chart option(s): {', '.join(unknown)}", details={"allowed": sorted(known)})
        options["series"] = [Series.from_dict(s) for s in options["series"]]
        return cls(**options)


def _series_from(values: Sequence[Any] | Mapping[str, Sequence[Any]], default_name: str) -> list[Series]:
    if isinstance(values, Mapping):
        return [Series(str(name), list(vals)) for name, vals in values.items()]
    return [Series(default_name, list(values))]


def bar_chart(
    categories: Sequence[Any],
    values: Sequence[Any] | Mapping[str, Sequence[Any]],
    *,
    stacked: bool = False,
    horizontal: bool = False,
    **options: Any,
) -> ChartSpec:
    """Bar chart; pass a mapping of series name to values for grouped or stacked bars."""
    return ChartSpec("bar", _series_from(values, "value"), list(categories), stacked=stacked, horizontal=horizontal, **options)


def line_chart(
    x: Sequence[Any],
    values: Sequence[Any] | Mapping[str, Sequence[Any]],
    **options: Any,
) -> ChartSpec:
    """Line chart over ``x``; numeric x values are spaced proportionally, others evenly."""
    series = _series_from(values, "value")
    numeric = bool(x) and all(isinstance(v, (int, float, decimal.Decimal)) and not isinstance(v, bool) for v in x)
    if numeric:
        series = [Series(s.name, s.values, [float(v) for v in x], s.color) for s in series]
        return ChartSpec("line", series, [], **options)
    return ChartSpec("line", series, [str(v) for v in x], **options)


def scatter_chart(points: Sequence[tuple[Any, Any]] | Mapping[str, Sequence[tuple[Any, Any]]], **options: Any) -> ChartSpec:
    """Scatter plot from ``(x, y)`` pairs, or a mapping of series name to pairs."""
    groups = points if isinstance(points, Mapping) else {"points": points}
    series = []
    for name, pairs in groups.items():
        pairs = list(pairs)
        series.append(Series(str(name), [p[1] for p in pairs], [p[0] for p in pairs]))
    return ChartSpec("scatter", series, **options)


def histogram_chart(values: Iterable[Any], bins: int | str = "auto", *, name: str = "values", **options: Any) -> ChartSpec:
    """Distribution of raw ``values``; binning happens when the chart is drawn."""
    return ChartSpec("histogram", [Series(name, list(values))], bins=bins, **options)


def pie_chart(labels: Sequence[Any], values: Sequence[Any], *, donut: bool = False, **options: Any) -> ChartSpec:
    """Pie (or donut) chart of parts of a whole."""
    return ChartSpec("pie", [Series("share", list(values))], list(labels), donut=donut, **options)


def sparkline_chart(values: Iterable[Any], **options: Any) -> ChartSpec:
    """A word-sized trend line."""
    return ChartSpec("sparkline", [Series("trend", list(values))], **options)


def chart_from_table(table: Table, kind: str, x: str | None = None, y: str | Sequence[str] | None = None, **options: Any) -> ChartSpec:
    """Build a chart from table columns.

    ``x`` names the category (or numeric x) column and ``y`` one or more
    value columns; ``y`` defaults to every numeric column other than ``x``.
    Histograms and sparklines use the single ``y`` column.
    """
    if x is not None and x not in table.schema:
        table.schema.field(x)  # raises ColumnNotFoundError with a suggestion
    if y is None:
        names = [f.name for f in table.schema if f.dtype.is_numeric and f.name != x]
    else:
        names = [y] if isinstance(y, str) else list(y)
    if not names:
        raise ConfigError("no numeric columns to chart", details={"columns": table.columns})
    table.schema.require(names)
    columns = {name: table.column(name) for name in names}
    kind = kind.lower()
    if kind in ("histogram", "sparkline"):
        if len(names) != 1:
            raise ConfigError(f"{kind} charts use exactly one value column", details={"columns": names})
        options.setdefault("x_label", names[0])
        if kind == "histogram":
            return histogram_chart(columns[names[0]], name=names[0], **options)
        return sparkline_chart(columns[names[0]], **options)
    if x is None:
        raise ConfigError(f"{kind} charts need an x column")
    xs = table.column(x)
    options.setdefault("x_label", x)
    if len(names) == 1:
        options.setdefault("y_label", names[0])
    if kind == "bar":
        return bar_chart(xs, columns, **options)
    if kind == "line":
        return line_chart(xs, columns, **options)
    if kind == "scatter":
        groups = {name: [(a, b) for a, b in zip(xs, values) if not is_null(a)] for name, values in columns.items()}
        return scatter_chart(groups, **options)
    if kind == "pie":
        return pie_chart(xs, columns[names[0]], **options)
    raise ConfigError(f"unknown chart kind {kind!r}", details={"available": list(CHART_KINDS)})
