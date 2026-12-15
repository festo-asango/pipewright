"""Column naming helpers: case styles, de-duplication and prefixes.

``split_words`` understands snake_case, kebab-case, camelCase, PascalCase,
acronyms (``HTTPServer`` -> ``http``, ``server``) and digit boundaries, so
every case style can be converted to every other one.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Callable, Iterable

from ..core.errors import TransformError

_WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z0-9])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_SEPARATORS_RE = re.compile(r"[\s_\-./:]+")


def split_words(name: str) -> list[str]:
    """Split an identifier into lower-case words.

    >>> split_words("userID_HTTPStatus-code")
    ['user', 'id', 'http', 'status', 'code']
    """
    words: list[str] = []
    for chunk in _SEPARATORS_RE.split(_strip_accents(name)):
        if not chunk:
            continue
        found = _WORD_RE.findall(chunk)
        if not found:
            # Characters outside [A-Za-z0-9] form a word of their own.
            words.append(chunk.lower())
            continue
        words.extend(word.lower() for word in found)
    return words


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def to_snake(name: str) -> str:
    return "_".join(split_words(name))


def to_kebab(name: str) -> str:
    return "-".join(split_words(name))


def to_camel(name: str) -> str:
    words = split_words(name)
    if not words:
        return ""
    return words[0] + "".join(w.capitalize() for w in words[1:])


def to_pascal(name: str) -> str:
    return "".join(w.capitalize() for w in split_words(name))


def to_title(name: str) -> str:
    return " ".join(w.capitalize() for w in split_words(name))


def to_constant(name: str) -> str:
    return "_".join(split_words(name)).upper()
