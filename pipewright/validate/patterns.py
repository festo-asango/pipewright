"""Shape patterns and semantic classes of string values.

:func:`pattern_of` reduces a string to its character classes: letters become
``A`` (or ``a`` for lower case when ``case_sensitive``), digits ``9``,
whitespace a single space, and punctuation is kept.  ``"AB-123"`` becomes
``"AA-999"``; with ``collapse`` runs are shortened (``"A+-9+"``) so values of
different lengths share a pattern.  Profiles report the most common patterns
and rule suggestion turns a dominant pattern back into a regular expression
with :func:`pattern_to_regex`.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Iterable

_SEMANTIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("uuid", re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")),
    ("email", re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")),
    ("url", re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^\s]+$")),
    ("ipv4", re.compile(r"^(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)$")),
    ("iso_datetime", re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$")),
    ("iso_date", re.compile(r"^\d{4}-\d{2}-\d{2}$")),
    ("time", re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")),
    ("integer", re.compile(r"^[+-]?\d+$")),
    ("decimal", re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?$")),
    ("currency", re.compile(r"^[+-]?[$€£¥]\s?\d{1,3}(?:,?\d{3})*(?:\.\d+)?$")),
    ("percentage", re.compile(r"^[+-]?\d+(?:\.\d+)?\s?%$")),
    ("phone", re.compile(r"^\+?[\d\s().-]{7,20}$")),
    ("boolean", re.compile(r"^(?i:true|false|yes|no|y|n|t|f)$")),
    ("code", re.compile(r"^[A-Z0-9]+(?:[-_/][A-Z0-9]+)+$")),
    ("identifier", re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")),
)


def pattern_of(value: str, *, case_sensitive: bool = False, collapse: bool = False, max_length: int = 64) -> str:
    """Character-class pattern of ``value``.

    Patterns longer than ``max_length`` are truncated with a trailing ``…``
    so free text does not produce unbounded pattern keys.
    """
    out: list[str] = []
    for char in value:
        if char.isdigit():
            symbol = "9"
        elif char.isalpha():
            symbol = "a" if case_sensitive and char.islower() else "A"
        elif char.isspace():
            symbol = " "
        else:
            symbol = char
        if collapse and out and out[-1] in (symbol, symbol + "+") and symbol in "Aa9":
            out[-1] = symbol + "+"
            continue
        if symbol == " " and out and out[-1] == " ":
            continue
        out.append(symbol)
    pattern = "".join(out)
    if len(pattern) > max_length:
        pattern = pattern[: max_length - 1] + "…"
    return pattern


def pattern_to_regex(pattern: str, *, case_sensitive: bool = False, collapsed: bool = False) -> str:
    """Regular expression matching every string with the given :func:`pattern_of` pattern.

    Handles plain (``"AA-999"``) and, with ``collapsed``, collapsed
    (``"A+-9+"``) patterns, where ``+`` after a class means "one or more";
    in plain patterns ``+`` is a literal character.  Raises
    :class:`ValueError` for truncated patterns.
    """
    if pattern.endswith("…"):
        raise ValueError("cannot convert a truncated pattern to a regular expression")
    classes = {
        "9": r"\d",
        "A": "[A-Z]" if case_sensitive else "[A-Za-z]",
        "a": "[a-z]",
        " ": r"\s+",
    }
    parts: list[str] = []
    i = 0
    while i < len(pattern):
        char = pattern[i]
        repeat = collapsed and i + 1 < len(pattern) and pattern[i + 1] == "+" and char in classes
        token = classes.get(char, re.escape(char))
        count = 1
        if not repeat and char in classes and char != " ":
            while i + count < len(pattern) and pattern[i + count] == char:
                count += 1
        if repeat:
            parts.append(token + "+")
            i += 2
            continue
        parts.append(token if count == 1 else f"{token}{{{count}}}")
        i += count
    return "".join(parts)


def semantic_type(value: str) -> str:
    """Best-guess semantic class of a string (``email``, ``uuid``, ``iso_date``...) or ``"text"``."""
    stripped = value.strip()
    if not stripped:
        return "blank"
    for label, regex in _SEMANTIC_PATTERNS:
        if regex.match(stripped):
            return label
    return "text"


def top_patterns(values: Iterable[str], k: int = 10, *, collapse: bool = False, case_sensitive: bool = False) -> list[tuple[str, int]]:
    """The ``k`` most frequent patterns with their counts (ties by first appearance)."""
    counts: Counter[str] = Counter()
    for value in values:
        counts[pattern_of(value, case_sensitive=case_sensitive, collapse=collapse)] += 1
    return counts.most_common(k)


def semantic_summary(values: Iterable[str]) -> dict[str, int]:
    """Counts of :func:`semantic_type` labels, most frequent first."""
    counts: Counter[str] = Counter(semantic_type(v) for v in values)
    return dict(counts.most_common())

