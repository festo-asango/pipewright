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
