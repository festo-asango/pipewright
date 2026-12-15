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


def jaro_winkler(a: str, b: str, *, prefix_weight: float = 0.1, max_prefix: int = 4, boost_threshold: float = 0.7) -> float:
    """Jaro-Winkler similarity: Jaro boosted for a common prefix.

    The boost is applied only when the Jaro score exceeds
    ``boost_threshold`` (0.7 in Winkler's original formulation).
    ``prefix_weight * max_prefix`` must not exceed 1.
    """
    if prefix_weight < 0 or prefix_weight * max_prefix > 1:
        details = {"prefix_weight": prefix_weight, "max_prefix": max_prefix}
        raise ConfigError("jaro_winkler requires 0 <= prefix_weight * max_prefix <= 1", details=details)
    score = jaro(a, b)
    if score <= boost_threshold:
        return score
    prefix = 0
    for ca, cb in zip(a[:max_prefix], b[:max_prefix]):
        if ca != cb:
            break
        prefix += 1
    return score + prefix * prefix_weight * (1 - score)


def ngrams(text: str, n: int = 2, *, pad: bool = False, pad_char: str = " ") -> list[str]:
    """Character n-grams of ``text``.

    With ``pad`` the text is padded with ``n - 1`` copies of ``pad_char`` on
    both sides so that the first and last characters get their own grams.
    Strings shorter than ``n`` yield themselves as a single gram.
    """
    if n < 1:
        raise ConfigError("n-gram size must be at least 1", details={"n": n})
    if pad and n > 1:
        text = pad_char * (n - 1) + text + pad_char * (n - 1)
    if len(text) < n:
        return [text] if text else []
    return [text[i : i + n] for i in range(len(text) - n + 1)]


def jaccard(a: str, b: str, n: int = 2) -> float:
    """Jaccard index of the two strings' n-gram sets."""
    set_a, set_b = set(ngrams(a, n)), set(ngrams(b, n))
    if not set_a and not set_b:
        return 1.0
    return len(set_a & set_b) / len(set_a | set_b)


def _tokens(text: str) -> list[str]:
    return "".join(ch if ch.isalnum() else " " for ch in text.lower()).split()


def token_sort_ratio(a: str, b: str, scorer: Scorer = levenshtein_ratio) -> float:
    """Compare after sorting words, so word order does not matter."""
    return scorer(" ".join(sorted(_tokens(a))), " ".join(sorted(_tokens(b))))


def token_set_ratio(a: str, b: str, scorer: Scorer = levenshtein_ratio) -> float:
    """Compare shared and differing word sets; a subset of words scores highly.

    ``"pipewright"`` vs ``"pipewright data toolkit"`` scores ``1.0`` because
    every word of the shorter string occurs in the longer one.
    """
    set_a, set_b = set(_tokens(a)), set(_tokens(b))
    if not set_a and not set_b:
        return 1.0
    common = " ".join(sorted(set_a & set_b))
    combined_a = f"{common} {' '.join(sorted(set_a - set_b))}".strip()
    combined_b = f"{common} {' '.join(sorted(set_b - set_a))}".strip()
    candidates = [scorer(combined_a, combined_b)]
    if common:
        candidates += [scorer(common, combined_a), scorer(common, combined_b)]
    return max(candidates)


SCORERS: dict[str, Scorer] = {
    "levenshtein": levenshtein_ratio, "jaro": jaro, "jaro_winkler": jaro_winkler, "jaccard": jaccard,
    "token_sort": token_sort_ratio, "token_set": token_set_ratio,
}


def get_scorer(scorer: str | Scorer) -> Scorer:
    """Resolve a scorer given by name (see :data:`SCORERS`) or return a callable unchanged."""
    if callable(scorer):
        return scorer
    try:
        return SCORERS[scorer]
    except KeyError:
        raise ConfigError(f"unknown similarity scorer {scorer!r}; expected one of {', '.join(sorted(SCORERS))}", details={"scorer": scorer}) from None
