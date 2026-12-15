"""English pluralisation and singularisation for messages and generated names.

The rules cover regular English inflection plus the common irregular and
uncountable nouns that show up in data work (``"index"`` -> ``"indices"``,
``"datum"`` -> ``"data"``, ``"series"`` stays ``"series"``).  The original
capitalisation of the word is preserved::

    >>> pluralize("Category")
    'Categories'
    >>> plural_phrase(1, "file"), plural_phrase(3, "file")
    ('1 file', '3 files')
"""

from __future__ import annotations

import re

__all__ = ["plural_phrase", "pluralize", "singularize"]

_IRREGULAR = {
    "person": "people", "man": "men", "woman": "women", "child": "children", "mouse": "mice", "louse": "lice",
    "goose": "geese", "tooth": "teeth", "foot": "feet", "ox": "oxen", "die": "dice", "cactus": "cacti", "radius": "radii",
    "criterion": "criteria", "phenomenon": "phenomena", "schema": "schemas", "quiz": "quizzes",
}
_IRREGULAR_SINGULAR = {plural: singular for singular, plural in _IRREGULAR.items()}

_UNCOUNTABLE = frozenset(
    "equipment information rice money species series fish sheep deer moose bison "
    "news metadata software hardware feedback staff aircraft offspring".split()
)

_PLURAL_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.IGNORECASE), r)
    for p, r in [
        (r"(matr|vert|ind|append)(?:ix|ex)$", r"\1ices"),
        (r"(alias|status|virus|campus|bus|census|bonus)$", r"\1es"),
        (r"(octop)us$", r"\1uses"),
        (r"(ax|test|cris|diagnos|analys|bas|synops|thes|ellips|hypothes|parenthes)is$", r"\1es"),
        (r"([ti])um$", r"\1a"),
        (r"(buffal|tomat|potat|her|ech|torped|vet)o$", r"\1oes"),
        (r"(x|ch|ss|sh|zz|s)$", r"\1es"),
        (r"([^aeiouy]|qu)y$", r"\1ies"),
        (r"(?:([^f])fe|([lr]|lea|loa|thie|shea)f)$", r"\1\2ves"),
        (r"(hive|move|wave|cave|drive|archive)$", r"\1s"),
        (r"$", "s"),
    ]
]

_SINGULAR_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.IGNORECASE), r)
    for p, r in [
        (r"(matr|append)ices$", r"\1ix"),
        (r"(vert|ind)ices$", r"\1ex"),
        (r"(alias|status|virus|campus|bus|census|bonus)es$", r"\1"),
        (r"(octop)uses$", r"\1us"),
        (r"(ax|test|cris|diagnos|analys|bas|synops|thes|ellips|hypothes|parenthes)es$", r"\1is"),
        (r"(dat|medi|curricul|memorand|strat|bacteri|stadi)a$", r"\1um"),
        (r"(buffal|tomat|potat|her|ech|torped|vet)oes$", r"\1o"),
        (r"(hive|move|wave|cave|drive|archive)s$", r"\1"),
        (r"(x|ch|ss|sh|zz)es$", r"\1"),
        (r"([^aeiouy]|qu)ies$", r"\1y"),
        (r"(?:([lr])ves|(kni|wi|li)ves)$", r"\1\2f"),
        (r"(shel|hal|cal|wol|loa|thie|lea|sel|el)ves$", r"\1f"),
        (r"([^s])s$", r"\1"),
    ]
]

# "knives" -> "knife", "wives" -> "wife", "lives" -> "life" need an "e".
_FE_STEMS = frozenset({"kni", "wi", "li"})


def _match_case(template: str, word: str) -> str:
    if template.isupper() and len(template) > 1:
        return word.upper()
    if template[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


def _split_compound(word: str) -> tuple[str, str]:
    """Split ``"user_category"`` into ``("user_", "category")``; only the tail inflects."""
    match = re.search(r"[A-Za-z]+$", word)
    if match is None:
        return word, ""
    tail = match.group(0)
    # Inflect only the last hump of camel-case identifiers: "UserCategory".
    hump = re.search(r"[A-Z][a-z]+$", tail)
    if hump is not None and hump.start() > 0:
        tail = hump.group(0)
    return word[: len(word) - len(tail)], tail


def pluralize(word: str, count: int | float | None = None) -> str:
    """Return the plural of ``word``; with ``count == 1`` the word is returned unchanged.

    Only the trailing word of a compound identifier is inflected, so
    ``"order_item"`` becomes ``"order_items"`` and ``"UserCategory"`` becomes
    ``"UserCategories"``.
    """
    if count is not None and abs(count) == 1:
        return word
    head, tail = _split_compound(word)
    if not tail:
        return word
    lower = tail.lower()
    if lower in _UNCOUNTABLE or lower in _IRREGULAR_SINGULAR:
        return word
    if lower in _IRREGULAR:
        return head + _match_case(tail, _IRREGULAR[lower])
    for pattern, replacement in _PLURAL_RULES:
        if pattern.search(tail):
            result = pattern.sub(replacement, tail, count=1)
            return head + (result.upper() if tail.isupper() and len(tail) > 1 else result)
    return word  # pragma: no cover - the final rule always matches


def singularize(word: str) -> str:
    """Return the singular of ``word`` (the inverse of :func:`pluralize`)."""
    head, tail = _split_compound(word)
    if not tail:
        return word
    lower = tail.lower()
    if lower in _UNCOUNTABLE or lower in _IRREGULAR:
        return word
    if lower in _IRREGULAR_SINGULAR:
        return head + _match_case(tail, _IRREGULAR_SINGULAR[lower])
    if lower.endswith("ss") or lower.endswith("us") or lower.endswith("is"):
        return word
    for pattern, replacement in _SINGULAR_RULES:
        match = pattern.search(tail)
        if match is None:
            continue
        result = pattern.sub(replacement, tail, count=1)
        stem = match.group(2) if pattern.groups >= 2 else None
        if stem and stem.lower() in _FE_STEMS:
            result += "e"
        return head + (result.upper() if tail.isupper() and len(tail) > 1 else result)
    return word


def plural_phrase(count: int | float, word: str, *, plural: str | None = None, thousands: bool = True) -> str:
    """Format a count with a correctly inflected noun: ``plural_phrase(3, "row")`` -> ``"3 rows"``.

    ``plural`` overrides the computed plural form; ``thousands`` inserts
    thousands separators into integer counts.
    """
    if isinstance(count, int) and thousands:
        number = f"{count:,}"
    else:
        number = f"{count:g}" if isinstance(count, float) else str(count)
    noun = word if abs(count) == 1 else (plural or pluralize(word))
    return f"{number} {noun}"
