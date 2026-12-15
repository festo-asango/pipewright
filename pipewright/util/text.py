"""String helpers: case conversion, slugs, truncation, wrapping and Unicode cleanup.

Case conversion is driven by :func:`split_words`, which understands
separators (spaces, ``_``, ``-``, ``.``, ``/``), camel-case humps, acronyms
(``"HTTPServer"`` -> ``["HTTP", "Server"]``) and digit runs, so every style
can be converted into every other style::

    >>> snake_case("parseHTTPResponse2")
    'parse_http_response_2'
    >>> pascal_case("user-id")
    'UserId'
"""

from __future__ import annotations

import re
import unicodedata
from typing import Callable, Iterable

from ..core.errors import ConfigError

__all__ = [
    "CASE_STYLES", "camel_case", "collapse_whitespace", "constant_case", "convert_case", "kebab_case",
    "normalize_unicode", "pascal_case", "slugify", "snake_case", "split_words", "strip_accents", "title_case",
    "to_ascii", "truncate", "wrap",
]

_NORMAL_FORMS = ("NFC", "NFD", "NFKC", "NFKD")

# Letters that carry no combining mark in Unicode and therefore survive NFKD.
_TRANSLIT_TABLE = str.maketrans({
    "ß": "ss", "ẞ": "SS", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O", "đ": "d",
    "Đ": "D", "ð": "d", "Ð": "D", "ł": "l", "Ł": "L", "þ": "th", "Þ": "Th", "ı": "i",
})

_SMALL_WORDS = frozenset("a an and as at but by en for if in nor of on or per the to v vs via with".split())


def normalize_unicode(text: str, form: str = "NFC") -> str:
    """Return ``text`` in Unicode normal form ``form`` (NFC, NFD, NFKC or NFKD)."""
    form = form.upper()
    if form not in _NORMAL_FORMS:
        raise ConfigError(f"unknown Unicode normal form {form!r}; expected one of {', '.join(_NORMAL_FORMS)}", details={"form": form})
    return unicodedata.normalize(form, text)


def strip_accents(text: str, *, transliterate: bool = True) -> str:
    """Remove diacritics: ``"Crème Brûlée"`` -> ``"Creme Brulee"``.

    Characters are decomposed (NFKD) and combining marks dropped.  With
    ``transliterate`` letters that have no decomposition, such as ``ß`` or
    ``ø``, are replaced by their conventional Latin spelling.
    """
    if transliterate:
        text = text.translate(_TRANSLIT_TABLE)
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return unicodedata.normalize("NFC", stripped)


def to_ascii(text: str, replacement: str = "") -> str:
    """Strip accents and replace any remaining non-ASCII character with ``replacement``."""
    stripped = strip_accents(text)
    return "".join(ch if ord(ch) < 128 else replacement for ch in stripped)


def collapse_whitespace(text: str) -> str:
    """Replace every run of whitespace with a single space and trim the ends."""
    return " ".join(text.split())
