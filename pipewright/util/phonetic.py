"""Phonetic codes for matching names that sound alike.

* :func:`soundex` implements American Soundex (``"Robert"`` and ``"Rupert"``
  both encode to ``"R163"``).
* :func:`metaphone` implements a simplified version of Lawrence Philips'
  original Metaphone, which models English pronunciation more closely
  (``"Knight"`` encodes to ``"NT"``; ``"Smith"`` and ``"Smyth"`` to ``"SM0"``).

Input is reduced to ASCII letters first, so accented names encode like
their unaccented spelling.
"""

from __future__ import annotations

from ..core.errors import ConfigError
from .text import to_ascii

__all__ = ["metaphone", "phonetic_key", "soundex"]

_SOUNDEX_CODES = {letter: str(digit) for digit, group in enumerate(("BFPV", "CGJKQSXZ", "DT", "L", "MN", "R"), 1) for letter in group}
_VOWELS = frozenset("AEIOU")
_FRONT_VOWELS = frozenset("EIY")
# Metaphone consonants that always map to the same code.
_DIRECT = {"Q": "K", "V": "F", "X": "KS", "Z": "S"}


def _letters(word: str) -> str:
    return "".join(ch for ch in to_ascii(word).upper() if "A" <= ch <= "Z")


def soundex(word: str, length: int = 4) -> str:
    """American Soundex code of ``word``, padded with zeros to ``length``.

    Letters with the same code that are adjacent, or separated only by ``H``
    or ``W``, are coded once; a vowel between them causes both to be coded.
    Returns ``""`` when the word contains no letters.
    """
    if length < 1:
        raise ConfigError("soundex length must be at least 1", details={"length": length})
    letters = _letters(word)
    if not letters:
        return ""
    first = letters[0]
    code = [first]
    last = _SOUNDEX_CODES.get(first, "")
    for ch in letters[1:]:
        digit = _SOUNDEX_CODES.get(ch, "")
        if digit and digit != last:
            code.append(digit)
        if ch not in "HW":
            last = digit
    return "".join(code)[:length].ljust(length, "0")


def metaphone(word: str, max_length: int | None = None) -> str:
    """Simplified Metaphone key of ``word``.

    ``0`` (zero) stands for the "th" sound and ``X`` for "sh"/"ch".  With
    ``max_length`` the key is truncated, which is common when keys are used
    for blocking candidates.
    """
    text = _letters(word)
    if not text:
        return ""
    if text[:2] in ("KN", "GN", "PN", "AE", "WR"):
        text = text[1:]
    if text[0] == "X":
        text = "S" + text[1:]
    elif text[:2] == "WH":
        text = "W" + text[2:]

    out: list[str] = []
    size = len(text)

    def at(index: int) -> str:
        return text[index] if 0 <= index < size else ""

    for i, ch in enumerate(text):
        if ch == at(i - 1) and ch != "C":
            continue
        nxt, after = at(i + 1), at(i + 2)
        if ch in _VOWELS:
            if i == 0:
                out.append(ch)
        elif ch == "B":
            if not (at(i - 1) == "M" and i == size - 1):
                out.append("B")
        elif ch == "C":
            if nxt == "I" and after == "A":
                out.append("X")
            elif nxt == "H":
                out.append("K" if at(i - 1) == "S" else "X")
            elif nxt in _FRONT_VOWELS:
                if at(i - 1) != "S":
                    out.append("S")
            else:
                out.append("K")
        elif ch == "D":
            out.append("J" if nxt == "G" and after in _FRONT_VOWELS else "T")
        elif ch == "G":
            if nxt == "H" and not (i + 2 >= size or after in _VOWELS):
                continue
            if nxt == "N" and (i + 2 == size or text[i + 1 :] == "NED"):
                continue
            if at(i - 1) == "D" and nxt in _FRONT_VOWELS:
                continue
            out.append("J" if nxt in _FRONT_VOWELS and at(i - 1) != "G" else "K")
        elif ch == "H":
            if at(i - 1) in "CSPTG" and i > 0:
                continue
            if at(i - 1) in _VOWELS and nxt not in _VOWELS:
                continue
            out.append("H")
        elif ch == "K":
            if at(i - 1) != "C":
                out.append("K")
        elif ch == "P":
            out.append("F" if nxt == "H" else "P")
        elif ch == "S":
            out.append("X" if nxt == "H" or (nxt == "I" and after in ("O", "A")) else "S")
        elif ch == "T":
            if nxt == "I" and after in ("O", "A"):
                out.append("X")
            elif nxt == "H":
                out.append("0")
            elif not (nxt == "C" and after == "H"):
                out.append("T")
        elif ch in "WY":
            if nxt in _VOWELS:
                out.append(ch)
        else:
            out.append(_DIRECT.get(ch, ch))
    key = "".join(out)
    return key[:max_length] if max_length is not None else key


def phonetic_key(word: str, algorithm: str = "soundex") -> str:
    """Encode ``word`` with the named algorithm (``"soundex"`` or ``"metaphone"``)."""
    if algorithm == "soundex":
        return soundex(word)
    if algorithm == "metaphone":
        return metaphone(word)
    raise ConfigError(f"unknown phonetic algorithm {algorithm!r}; expected 'soundex' or 'metaphone'", details={"algorithm": algorithm})
