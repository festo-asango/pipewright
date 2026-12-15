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


def to_dot(name: str) -> str:
    return ".".join(split_words(name))


CASE_STYLES: dict[str, Callable[[str], str]] = {
    "snake": to_snake,
    "kebab": to_kebab,
    "camel": to_camel,
    "pascal": to_pascal,
    "title": to_title,
    "constant": to_constant,
    "dot": to_dot,
    "lower": str.lower,
    "upper": str.upper,
}


def convert_case(name: str, style: str) -> str:
    """Convert ``name`` to one of :data:`CASE_STYLES`."""
    try:
        converter = CASE_STYLES[style.strip().lower()]
    except KeyError:
        raise TransformError(
            f"unknown case style {style!r}; expected one of {', '.join(CASE_STYLES)}",
            details={"style": style},
        ) from None
    result = converter(name)
    return result or name


def unique_name(base: str, taken: Iterable[str], *, separator: str = "_") -> str:
    """Return ``base`` or ``base_2``, ``base_3``... whichever is not taken."""
    existing = set(taken)
    if base not in existing:
        return base
    counter = 2
    while f"{base}{separator}{counter}" in existing:
        counter += 1
    return f"{base}{separator}{counter}"


def dedupe_names(names: Iterable[str], *, separator: str = "_") -> list[str]:
    """Make every name unique by suffixing repeats, keeping order."""
    result: list[str] = []
    seen: set[str] = set()
    for name in names:
        candidate = unique_name(name, seen, separator=separator)
        seen.add(candidate)
        result.append(candidate)
    return result


def sanitize(name: str, *, replacement: str = "_") -> str:
    """Turn arbitrary text (e.g. a pivot value) into a safe column name."""
    text = _strip_accents(str(name)).strip()
    text = re.sub(r"[^0-9A-Za-z_]+", replacement, text)
    text = re.sub(re.escape(replacement) + "{2,}", replacement, text) if replacement else text
    text = text.strip(replacement) if replacement else text
    if not text:
        return "column"
    if text[0].isdigit():
        text = f"{replacement or '_'}{text}"
    return text


def check_unique(names: Iterable[str], context: str) -> None:
    """Raise :class:`TransformError` if ``names`` contains duplicates."""
    seen: set[str] = set()
    duplicates: list[str] = []
    for name in names:
        if name in seen and name not in duplicates:
            duplicates.append(name)
        seen.add(name)
    if duplicates:
        raise TransformError(
            f"{context} would produce duplicate column name(s): {', '.join(map(repr, duplicates))}",
            details={"duplicates": duplicates},
        )
