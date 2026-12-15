"""Fuzzy matching of strings against candidate lists, and near-duplicate clustering.

Choices may be any iterable of strings or a mapping from keys to strings; in
the mapping case each :class:`Match` reports the key, which makes it easy to
match against labels while returning ids::

    >>> best_match("aple", ["apple", "maple", "grape"]).choice
    'apple'
    >>> [m.key for m in top_k("york new", {1: "New York City", 2: "Newark"}, k=1, scorer="token_set")]
    [1]

Before scoring, both sides go through a *processor* (by default
:func:`default_processor`: lower-case, accents stripped, punctuation removed)
so that ``"Café"`` and ``"cafe"`` compare as equal.
"""

from __future__ import annotations

import dataclasses
import heapq
from collections import defaultdict
from typing import Any, Callable, Hashable, Iterable, Mapping

from ..core.errors import ConfigError
from .similarity import Scorer, get_scorer
from .text import collapse_whitespace, strip_accents

__all__ = ["Match", "UnionFind", "best_match", "cluster", "default_processor", "extract", "top_k"]

Processor = Callable[[str], str]


@dataclasses.dataclass(frozen=True, order=True)
class Match:
    """A scored candidate; ``key`` is the mapping key or the position in the choice list."""

    score: float
    choice: str = dataclasses.field(compare=False)
    key: Any = dataclasses.field(compare=False)


def default_processor(text: str) -> str:
    """Lower-case, strip accents, turn punctuation into spaces and collapse whitespace."""
    cleaned = strip_accents(str(text)).lower()
    return collapse_whitespace("".join(ch if ch.isalnum() else " " for ch in cleaned))


def _identity(text: str) -> str:
    return text


def _resolve_processor(processor: Processor | None | bool) -> Processor:
    if processor is None or processor is True:
        return default_processor
    if processor is False:
        return _identity
    return processor


def _items(choices: Iterable[str] | Mapping[Any, str]) -> Iterable[tuple[Any, str]]:
    if isinstance(choices, Mapping):
        return choices.items()
    return enumerate(choices)


def _check_cutoff(cutoff: float) -> None:
    if not 0.0 <= cutoff <= 1.0:
        raise ConfigError("cutoff must be between 0 and 1", details={"cutoff": cutoff})


def extract(query: str, choices: Iterable[str] | Mapping[Any, str], *, scorer: str | Scorer = "levenshtein",
            cutoff: float = 0.0, processor: Processor | None | bool = None) -> Iterable[Match]:
    """Lazily score every choice and yield those scoring at least ``cutoff``.

    Choices that are empty after processing are skipped unless the query is
    empty as well.
    """
    _check_cutoff(cutoff)
    score_fn = get_scorer(scorer)
    process = _resolve_processor(processor)
    processed_query = process(query)
    for key, choice in _items(choices):
        processed = process(choice)
        if not processed and processed_query:
            continue
        score = score_fn(processed_query, processed)
        if score >= cutoff:
            yield Match(score, choice, key)
