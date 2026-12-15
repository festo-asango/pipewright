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


def best_match(query: str, choices: Iterable[str] | Mapping[Any, str], *, scorer: str | Scorer = "levenshtein",
               cutoff: float = 0.0, processor: Processor | None | bool = None) -> Match | None:
    """Return the highest-scoring choice at or above ``cutoff``, or ``None``.

    Ties are broken in favour of the earliest choice.  A perfect score stops
    the scan early.
    """
    best: Match | None = None
    for match in extract(query, choices, scorer=scorer, cutoff=cutoff, processor=processor):
        if best is None or match.score > best.score:
            best = match
            if match.score >= 1.0:
                break
    return best


def top_k(query: str, choices: Iterable[str] | Mapping[Any, str], k: int = 5, *, scorer: str | Scorer = "levenshtein",
          cutoff: float = 0.0, processor: Processor | None | bool = None) -> list[Match]:
    """The ``k`` best matches, best first; equal scores keep their input order."""
    if k < 1:
        raise ConfigError("k must be at least 1", details={"k": k})
    matches = enumerate(extract(query, choices, scorer=scorer, cutoff=cutoff, processor=processor))
    return [m for _, _, m in heapq.nlargest(k, ((m.score, -i, m) for i, m in matches), key=lambda e: e[:2])]


class UnionFind:
    """Disjoint-set forest with path compression and union by size.

    Elements are added lazily on first use; any hashable value works.
    """

    def __init__(self, elements: Iterable[Hashable] = ()) -> None:
        self._parent: dict[Hashable, Hashable] = {}
        self._size: dict[Hashable, int] = {}
        for element in elements:
            self.add(element)

    def add(self, element: Hashable) -> None:
        """Register ``element`` as its own singleton set if it is new."""
        if element not in self._parent:
            self._parent[element] = element
            self._size[element] = 1

    def find(self, element: Hashable) -> Hashable:
        """Return the representative of ``element``'s set."""
        self.add(element)
        root = element
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[element] != root:
            self._parent[element], element = root, self._parent[element]
        return root

    def union(self, a: Hashable, b: Hashable) -> bool:
        """Merge the sets of ``a`` and ``b``; returns ``False`` if already joined."""
        root_a, root_b = self.find(a), self.find(b)
        if root_a == root_b:
            return False
        if self._size[root_a] < self._size[root_b]:
            root_a, root_b = root_b, root_a
        self._parent[root_b] = root_a
        self._size[root_a] += self._size[root_b]
        return True

    def groups(self) -> list[list[Hashable]]:
        """All sets, each in insertion order, ordered by their first element."""
        grouped: dict[Hashable, list[Hashable]] = {}
        for element in self._parent:
            grouped.setdefault(self.find(element), []).append(element)
        return list(grouped.values())

    def __len__(self) -> int:
        return len(self._parent)


def cluster(strings: Iterable[str], threshold: float = 0.85, *, scorer: str | Scorer = "levenshtein",
            processor: Processor | None | bool = None, block_key: Callable[[str], Hashable] | None = None) -> list[list[str]]:
    """Group near-duplicate strings into the connected components of "similarity >= ``threshold``".

    ``block_key`` (e.g. the first letter or a Soundex code) restricts
    comparisons to strings sharing a key, cutting the quadratic cost on large
    inputs at the price of missing matches across blocks.  Clusters come
    largest first, ties in order of first appearance; every occurrence is kept.
    """
    _check_cutoff(threshold)
    score_fn = get_scorer(scorer)
    process = _resolve_processor(processor)
    items = list(strings)
    processed = [process(s) for s in items]
    forest = UnionFind(range(len(items)))

    by_text: dict[str, int] = {}
    unique: list[int] = []
    for index, text in enumerate(processed):
        if text in by_text:
            forest.union(by_text[text], index)
        else:
            by_text[text] = index
            unique.append(index)

    blocks: dict[Hashable, list[int]] = defaultdict(list)
    for index in unique:
        blocks[block_key(items[index]) if block_key else None].append(index)

    for members in blocks.values():
        for pos, i in enumerate(members):
            for j in members[pos + 1 :]:
                if forest.find(i) != forest.find(j) and score_fn(processed[i], processed[j]) >= threshold:
                    forest.union(i, j)

    groups = forest.groups()
    groups.sort(key=lambda group: (-len(group), group[0]))
    return [[items[i] for i in group] for group in groups]
