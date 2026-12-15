"""Drift between two datasets or two stored profiles.

Distribution measures:

* :func:`population_stability_index` (PSI) bins the reference sample by its
  quantiles and compares bin shares; ``< 0.1`` is usually read as stable,
  ``0.1-0.25`` as a moderate shift and ``> 0.25`` as significant.
* :func:`ks_test` computes the two-sample Kolmogorov-Smirnov statistic and an
  asymptotic p-value.

:func:`compare_profiles` combines them with schema drift (added, removed and
retyped columns), null-ratio changes and mean shifts measured in reference
standard deviations.  Profiles without stored samples still get a PSI from
their histograms, re-binned onto the reference bins assuming values are
spread uniformly within each bin.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any, Mapping, Sequence

from ..core.errors import ConfigError
from ..core.table import Table
from .profile import ColumnProfile, ProfileOptions, TableProfile, profile_table
from .stats import Bin, bin_counts, proportions, quantile_edges

PSI_STABLE = 0.1
PSI_SIGNIFICANT = 0.25


def psi_from_proportions(expected: Sequence[float], actual: Sequence[float], *, epsilon: float = 1e-4) -> float:
    """PSI of two aligned share vectors; empty bins are floored at ``epsilon``."""
    if len(expected) != len(actual):
        raise ValueError("PSI requires the same number of bins on both sides")
    total = 0.0
    for e, a in zip(expected, actual):
        e = max(e, epsilon)
        a = max(a, epsilon)
        total += (a - e) * math.log(a / e)
    return total


def population_stability_index(
    expected: Sequence[float],
    actual: Sequence[float],
    *,
    bins: int = 10,
    edges: Sequence[float] | None = None,
    epsilon: float = 1e-4,
) -> float:
    """PSI between a reference sample ``expected`` and a new sample ``actual``.

    Bins are the reference quantiles unless explicit ``edges`` are given;
    values outside the reference range fall into the outermost bins.
    """
    if not expected or not actual:
        raise ValueError("PSI requires two non-empty samples")
    cut = list(edges) if edges is not None else quantile_edges(expected, bins)
    if len(cut) < 2:
        raise ValueError("PSI requires at least two bin edges")
    return psi_from_proportions(
        proportions(bin_counts(expected, cut)), proportions(bin_counts(actual, cut)), epsilon=epsilon
    )


def categorical_psi(expected: Mapping[Any, float], actual: Mapping[Any, float], *, epsilon: float = 1e-4) -> float:
    """PSI between two category -> count (or share) mappings over the union of categories."""
    categories = list(dict.fromkeys([*expected, *actual]))
    e_total = sum(expected.values()) or 1.0
    a_total = sum(actual.values()) or 1.0
    e = [expected.get(c, 0) / e_total for c in categories]
    a = [actual.get(c, 0) / a_total for c in categories]
    return psi_from_proportions(e, a, epsilon=epsilon)


def psi_level(psi: float) -> str:
    """``"stable"``, ``"moderate"`` or ``"significant"`` for a PSI value."""
    if psi < PSI_STABLE:
        return "stable"
    return "moderate" if psi < PSI_SIGNIFICANT else "significant"


@dataclasses.dataclass(frozen=True)
class KSResult:
    """Two-sample Kolmogorov-Smirnov statistic ``D`` with its asymptotic p-value."""

    statistic: float
    p_value: float
    n: int
    m: int

    def significant(self, alpha: float = 0.05) -> bool:
        return self.p_value < alpha


def ks_statistic(a: Sequence[float], b: Sequence[float]) -> float:
    """Largest distance between the empirical CDFs of ``a`` and ``b``."""
    if not a or not b:
        raise ValueError("KS statistic requires two non-empty samples")
    x, y = sorted(a), sorted(b)
    n, m = len(x), len(y)
    i = j = 0
    distance = 0.0
    while i < n and j < m:
        value = min(x[i], y[j])
        while i < n and x[i] == value:
            i += 1
        while j < m and y[j] == value:
            j += 1
        distance = max(distance, abs(i / n - j / m))
    return distance


def ks_p_value(statistic: float, n: int, m: int) -> float:
    """Asymptotic p-value of the two-sample KS statistic (Stephens' small-sample correction)."""
    if statistic <= 0:
        return 1.0
    effective = math.sqrt(n * m / (n + m))
    lam = (effective + 0.12 + 0.11 / effective) * statistic
    total = 0.0
    for j in range(1, 101):
        term = 2 * (-1) ** (j - 1) * math.exp(-2 * j * j * lam * lam)
        total += term
        if abs(term) < 1e-12:
            break
    return min(1.0, max(0.0, total))


def ks_test(a: Sequence[float], b: Sequence[float]) -> KSResult:
    statistic = ks_statistic(a, b)
    return KSResult(statistic, ks_p_value(statistic, len(a), len(b)), len(a), len(b))


@dataclasses.dataclass
class DriftThresholds:
    """When a column change counts as drift.

    ``null_ratio`` is an absolute change in the null share, ``mean_shift`` a
    change of the mean in reference standard deviations, ``psi`` a PSI value,
    ``ks_alpha`` the KS significance level and ``distinct_change`` a relative
    change of the distinct count.
    """

    null_ratio: float = 0.05
    mean_shift: float = 0.5
    psi: float = 0.2
    ks_alpha: float = 0.01
    distinct_change: float = 0.5

    @classmethod
    def from_mapping(cls, value: "DriftThresholds | Mapping[str, float] | None") -> "DriftThresholds":
        if value is None:
            return cls()
        if isinstance(value, DriftThresholds):
            return value
        known = {f.name for f in dataclasses.fields(cls)}
        unknown = sorted(set(value) - known)
        if unknown:
            raise ConfigError(f"unknown drift threshold(s): {', '.join(unknown)}", details={"allowed": sorted(known)})
        return cls(**{k: float(v) for k, v in value.items()})


@dataclasses.dataclass
class ColumnDrift:
    """Changes of one column between the reference and the current data."""

    column: str
    status: str = "unchanged"
    dtype_before: str | None = None
    dtype_after: str | None = None
    null_ratio_before: float | None = None
    null_ratio_after: float | None = None
    mean_before: float | None = None
    mean_after: float | None = None
    mean_shift: float | None = None
    distinct_before: int | None = None
    distinct_after: int | None = None
    psi: float | None = None
    ks_statistic: float | None = None
    ks_p_value: float | None = None
    reasons: list[str] = dataclasses.field(default_factory=list)

    @property
    def drifted(self) -> bool:
        return bool(self.reasons)

    @property
    def null_ratio_change(self) -> float | None:
        if self.null_ratio_before is None or self.null_ratio_after is None:
            return None
        return self.null_ratio_after - self.null_ratio_before

    def to_dict(self) -> dict[str, Any]:
        data = {k: v for k, v in dataclasses.asdict(self).items() if v is not None and v != []}
        data["drifted"] = self.drifted
        if self.null_ratio_change is not None:
            data["null_ratio_change"] = round(self.null_ratio_change, 6)
        return data


@dataclasses.dataclass
class DriftReport:
    """Schema and distribution drift between two profiles."""

    row_count_before: int
    row_count_after: int
    columns: list[ColumnDrift]
    reference_name: str | None = None
    current_name: str | None = None

    @property
    def added_columns(self) -> list[str]:
        return [c.column for c in self.columns if c.status == "added"]

    @property
    def removed_columns(self) -> list[str]:
        return [c.column for c in self.columns if c.status == "removed"]

    @property
    def type_changes(self) -> dict[str, tuple[str | None, str | None]]:
        return {c.column: (c.dtype_before, c.dtype_after) for c in self.columns if c.status == "retyped"}

    @property
    def schema_drift(self) -> bool:
        return any(c.status in ("added", "removed", "retyped") for c in self.columns)

    @property
    def drifted_columns(self) -> list[ColumnDrift]:
        return [c for c in self.columns if c.drifted]

    @property
    def drifted(self) -> bool:
        return bool(self.drifted_columns)

    def column(self, name: str) -> ColumnDrift:
        for drift in self.columns:
            if drift.column == name:
                return drift
        raise KeyError(name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reference": self.reference_name,
            "current": self.current_name,
            "row_count_before": self.row_count_before,
            "row_count_after": self.row_count_after,
            "schema_drift": self.schema_drift,
            "drifted": self.drifted,
            "added_columns": self.added_columns,
            "removed_columns": self.removed_columns,
            "type_changes": {k: list(v) for k, v in self.type_changes.items()},
            "columns": [c.to_dict() for c in self.columns],
        }

    def to_text(self) -> str:
        names = f"{self.reference_name or 'reference'} -> {self.current_name or 'current'}"
        lines = [f"drift {names}: rows {self.row_count_before} -> {self.row_count_after}, "
                 f"{len(self.drifted_columns)} of {len(self.columns)} columns drifted"]
        for drift in self.columns:
            if drift.drifted:
                lines.append(f"  {drift.column}: " + "; ".join(drift.reasons))
        return "\n".join(lines)


def compare_profiles(
    reference: TableProfile,
    current: TableProfile,
    thresholds: DriftThresholds | Mapping[str, float] | None = None,
) -> DriftReport:
    """Detect schema and distribution drift from ``reference`` to ``current``."""
    limits = DriftThresholds.from_mapping(thresholds)
    drifts: list[ColumnDrift] = []
    for name, before in reference.columns.items():
        after = current.columns.get(name)
        if after is None:
            drifts.append(ColumnDrift(name, "removed", dtype_before=before.dtype, reasons=["column removed"]))
            continue
        drifts.append(_compare_column(before, after, limits))
    for name, after in current.columns.items():
        if name not in reference.columns:
            drifts.append(ColumnDrift(name, "added", dtype_after=after.dtype, reasons=["column added"]))
    return DriftReport(reference.row_count, current.row_count, drifts, reference.name, current.name)


def compare_tables(
    reference: Table,
    current: Table,
    *,
    columns: Sequence[str] | None = None,
    thresholds: DriftThresholds | Mapping[str, float] | None = None,
    sample_size: int = 10_000,
    bins: int = 10,
) -> DriftReport:
    """Profile both tables (keeping numeric samples for KS/PSI) and compare them."""
    options = ProfileOptions(keep_sample=sample_size, bins=bins, patterns=False,
                             columns=tuple(columns) if columns is not None else None)
    return compare_profiles(
        profile_table(reference, options, name="reference"),
        profile_table(current, options, name="current"),
        thresholds,
    )
