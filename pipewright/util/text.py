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


def split_words(text: str) -> list[str]:
    """Split identifiers or prose into words for case conversion.

    Boundaries are non-alphanumeric characters, lower-to-upper changes, the
    end of an acronym (``"HTTPServer"`` -> ``HTTP``, ``Server``) and
    letter/digit changes; apostrophes inside words are dropped (``"don't"``).
    """
    text = re.sub(r"(?<=\w)['’](?=\w)", "", text)
    words: list[str] = []
    current: list[str] = []
    previous = ""

    def flush() -> None:
        if current:
            words.append("".join(current))
            current.clear()

    for ch in text:
        if current and unicodedata.combining(ch):
            current.append(ch)
            continue
        if ch.isdigit():
            kind = "digit"
        elif ch.isupper():
            kind = "upper"
        elif ch.isalpha():
            kind = "lower"
        else:
            flush()
            previous = ""
            continue
        if current:
            if (kind == "digit") != (previous == "digit"):
                flush()
            elif kind == "upper" and previous == "lower":
                flush()
            elif kind == "lower" and previous == "upper" and len(current) > 1:
                last = current.pop()
                flush()
                current.append(last)
        current.append(ch)
        previous = kind
    flush()
    return words


def snake_case(text: str) -> str:
    """``"Hello World"`` -> ``"hello_world"``."""
    return "_".join(word.lower() for word in split_words(text))


def kebab_case(text: str) -> str:
    """``"Hello World"`` -> ``"hello-world"``."""
    return "-".join(word.lower() for word in split_words(text))


def constant_case(text: str) -> str:
    """``"Hello World"`` -> ``"HELLO_WORLD"``."""
    return "_".join(word.upper() for word in split_words(text))


def pascal_case(text: str) -> str:
    """``"hello world"`` -> ``"HelloWorld"``."""
    return "".join(word[:1].upper() + word[1:].lower() for word in split_words(text))


def camel_case(text: str) -> str:
    """``"hello world"`` -> ``"helloWorld"``."""
    pascal = pascal_case(text)
    return pascal[:1].lower() + pascal[1:]


def title_case(text: str, *, small_words: Iterable[str] | None = None) -> str:
    """Title-case prose, keeping short function words (``of``, ``the``...) lower case.

    The first and last words are always capitalised, all-caps words
    (acronyms) are kept, and separators and punctuation are preserved.
    """
    small = _SMALL_WORDS if small_words is None else frozenset(w.lower() for w in small_words)
    words = text.split()
    out = []
    for i, word in enumerate(words):
        core = word.strip("\"'([{.,;:!?")
        if len(core) > 1 and core.isupper():
            out.append(word)
        elif 0 < i < len(words) - 1 and core.lower() in small:
            out.append(word.lower())
        else:
            out.append("-".join(re.sub(r"[^\W\d_]", lambda m: m.group(0).upper(), part.lower(), count=1) for part in word.split("-")))
    return " ".join(out)


CASE_STYLES: dict[str, Callable[[str], str]] = {
    "snake": snake_case, "camel": camel_case, "pascal": pascal_case, "kebab": kebab_case, "title": title_case,
    "constant": constant_case,
}


def convert_case(text: str, style: str) -> str:
    """Convert ``text`` to the named case style (see :data:`CASE_STYLES`)."""
    try:
        converter = CASE_STYLES[style.lower()]
    except KeyError:
        raise ConfigError(f"unknown case style {style!r}; expected one of {', '.join(sorted(CASE_STYLES))}", details={"style": style}) from None
    return converter(text)


def slugify(text: str, *, separator: str = "-", max_length: int | None = None, lowercase: bool = True, allow_unicode: bool = False,
            stopwords: Iterable[str] = ()) -> str:
    """Build a URL- and filename-safe slug.

    Accents are stripped (unless ``allow_unicode``), every run of characters
    that are not letters or digits becomes ``separator`` and the result is
    trimmed.  ``max_length`` cuts at a word boundary where possible so slugs
    never end in a partial word or a dangling separator.

    >>> slugify("Hello, Wörld! 2024 edition", max_length=16)
    'hello-world-2024'
    """
    text = normalize_unicode(text, "NFKC") if allow_unicode else to_ascii(text)
    if lowercase:
        text = text.lower()
    text = re.sub(r"(?<=\w)['’](?=\w)", "", text)
    words = [w for w in re.split(r"[^\w]+|_+", text) if w]
    if stopwords:
        stop = {s.lower() for s in stopwords}
        kept = [w for w in words if w.lower() not in stop]
        words = kept or words
    slug = separator.join(words)
    if max_length is not None and len(slug) > max_length:
        if max_length <= 0:
            return ""
        cut = slug[: max_length + len(separator)]
        boundary = cut.rfind(separator) if separator else -1
        slug = cut[:boundary] if boundary > 0 else slug[:max_length]
        if separator:
            slug = slug.rstrip(separator)
    return slug


def truncate(text: str, width: int, *, ellipsis: str = "…", position: str = "end", word_boundary: bool = False) -> str:
    """Shorten ``text`` to at most ``width`` characters including ``ellipsis``.

    ``position`` chooses where text is removed: ``"end"`` (default),
    ``"start"`` or ``"middle"``.  With ``word_boundary`` an end truncation
    backs up to the last whitespace so that words are not cut in half.
    """
    if width < 0:
        raise ConfigError("truncate width must be non-negative", details={"width": width})
    if len(text) <= width:
        return text
    if width <= len(ellipsis):
        return ellipsis[:width]
    keep = width - len(ellipsis)
    if position == "end":
        head = text[:keep]
        if word_boundary:
            space = head.rstrip().rfind(" ")
            if space > 0 and not text[keep : keep + 1].isspace():
                head = head[:space]
        return head.rstrip() + ellipsis
    if position == "start":
        return ellipsis + text[len(text) - keep :].lstrip()
    if position == "middle":
        left = (keep + 1) // 2
        right = keep - left
        tail = text[len(text) - right :] if right else ""
        return text[:left] + ellipsis + tail
    raise ConfigError(f"unknown truncate position {position!r}; expected 'end', 'start' or 'middle'", details={"position": position})


def wrap(text: str, width: int = 70, *, indent: str = "", subsequent_indent: str | None = None, break_long_words: bool = True,
         preserve_paragraphs: bool = True, measure: Callable[[str], int] = len) -> str:
    """Greedy word wrap with first-line and hanging indentation.

    Paragraphs (separated by blank lines) are wrapped independently and the
    blank lines kept when ``preserve_paragraphs`` is true; otherwise the text
    is treated as a single paragraph.  ``measure`` computes the display width
    of a string, which lets callers plug in an ANSI- or wide-character-aware
    width function.
    """
    if subsequent_indent is None:
        subsequent_indent = indent
    if width <= max(measure(indent), measure(subsequent_indent)):
        raise ConfigError("wrap width must be larger than the indentation", details={"width": width, "indent": indent})
    paragraphs = re.split(r"\n\s*\n", text) if preserve_paragraphs else [text]
    return "\n\n".join("\n".join(_wrap_paragraph(p.split(), width, indent, subsequent_indent, break_long_words, measure)) for p in paragraphs)


def _wrap_paragraph(words: list[str], width: int, indent: str, subsequent_indent: str, break_long_words: bool,
                    measure: Callable[[str], int]) -> list[str]:
    lines: list[str] = []
    prefix = indent
    current: list[str] = []
    used = measure(prefix)
    pending = list(reversed(words))
    while pending:
        word = pending.pop()
        size = measure(word)
        gap = 1 if current else 0
        if used + gap + size <= width:
            current.append(word)
            used += gap + size
            continue
        if current:
            lines.append(prefix + " ".join(current))
            prefix, current = subsequent_indent, []
            used = measure(prefix)
            pending.append(word)
            continue
        head, tail = _split_to_width(word, width - used, measure) if break_long_words else (word, "")
        lines.append(prefix + head)
        prefix = subsequent_indent
        used = measure(prefix)
        if tail:
            pending.append(tail)
    if current or not lines:
        lines.append(prefix + " ".join(current))
    return lines


def _split_to_width(word: str, room: int, measure: Callable[[str], int]) -> tuple[str, str]:
    cut = 0
    while cut < len(word) and measure(word[: cut + 1]) <= room:
        cut += 1
    cut = max(cut, 1)
    return word[:cut], word[cut:]
