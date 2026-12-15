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
