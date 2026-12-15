"""String similarity measures.

Ratios and similarities are normalised to ``[0, 1]`` (``1.0`` = identical)
and share the signature ``scorer(a, b) -> float``, so they plug into
:mod:`pipewright.util.fuzzy`; :func:`get_scorer` resolves them by name.
"""

from __future__ import annotations

from typing import Callable

from ..core.errors import ConfigError

__all__ = [
    "SCORERS", "Scorer", "get_scorer", "jaccard", "jaro", "jaro_winkler", "levenshtein", "levenshtein_ratio",
    "ngrams", "token_set_ratio", "token_sort_ratio",
]

Scorer = Callable[[str, str], float]


def levenshtein(a: str, b: str, *, max_distance: int | None = None) -> int:
    """Edit distance counting insertions, deletions and substitutions.

    With ``max_distance`` the computation stops as soon as the distance is
    known to exceed the bound and returns ``max_distance + 1``, which makes
    filtering large candidate lists much cheaper.
    """
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    if max_distance is not None and len(a) - len(b) > max_distance:
        return max_distance + 1
    if not b:
        return len(a)
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        row_min = i
        for j, cb in enumerate(b, start=1):
            cost = min(current[j - 1] + 1, previous[j] + 1, previous[j - 1] + (ca != cb))
            current.append(cost)
            row_min = min(row_min, cost)
        if max_distance is not None and row_min > max_distance:
            return max_distance + 1
        previous = current
    return previous[-1]


def levenshtein_ratio(a: str, b: str) -> float:
    """``1 - distance / max(len(a), len(b))``; two empty strings score ``1.0``."""
    longest = max(len(a), len(b))
    if longest == 0:
        return 1.0
    return 1.0 - levenshtein(a, b) / longest


def jaro(a: str, b: str) -> float:
    """Jaro similarity, which rewards shared characters in nearby positions."""
    if a == b:
        return 1.0
    len_a, len_b = len(a), len(b)
    if not len_a or not len_b:
        return 0.0
    window = max(max(len_a, len_b) // 2 - 1, 0)
    matched_a = [False] * len_a
    matched_b = [False] * len_b
    matches = 0
    for i, ch in enumerate(a):
        lo, hi = max(0, i - window), min(i + window + 1, len_b)
        for j in range(lo, hi):
            if not matched_b[j] and b[j] == ch:
                matched_a[i] = matched_b[j] = True
                matches += 1
                break
    if matches == 0:
        return 0.0
    transpositions = 0
    j = 0
    for i in range(len_a):
        if not matched_a[i]:
            continue
        while not matched_b[j]:
            j += 1
        if a[i] != b[j]:
            transpositions += 1
        j += 1
    m = float(matches)
    return (m / len_a + m / len_b + (m - transpositions / 2) / m) / 3
