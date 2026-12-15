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
