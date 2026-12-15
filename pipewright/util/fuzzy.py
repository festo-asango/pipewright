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
