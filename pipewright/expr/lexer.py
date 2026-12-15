"""Hand-written lexer turning expression source text into tokens.

Supported lexemes:

* integers (``42``, ``1_000``), floats (``3.14``, ``.5``, ``2.``) and
  scientific notation (``1e-3``, ``6.02E23``);
* strings in single or double quotes with backslash escapes (``\\n``,
  ``\\t``, ``\\xHH``, ``\\uXXXX``, octal ...) and SQL-style doubled quotes
  (``'it''s'``).  Unknown escapes keep their backslash so that regular
  expressions such as ``'\\d+'`` survive unchanged;
* identifiers (``total_2``), keywords (case-insensitive) and back-ticked
  identifiers (`` `order id` ``, with doubled back ticks for a literal one);
* named parameters ``$name``, bound to values when the expression is compiled;
* operators and punctuation, matched longest-first.
"""

from __future__ import annotations

from typing import Iterator

from ..core.errors import ExpressionError
from .diagnostics import make_error
from .tokens import KEYWORDS, MULTI_CHAR_OPERATORS, SINGLE_CHAR_OPERATORS, Token, TokenKind

_SIMPLE_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "a": "\a",
    "0": "\0",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "`": "`",
}
_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}
_OCTAL_DIGITS = frozenset("01234567")


def _is_ident_start(ch: str) -> bool:
    return ch == "_" or ch.isalpha()


def _is_ident_part(ch: str) -> bool:
    return ch == "_" or ch.isalnum()


class Lexer:
    """Converts a source string into a list of :class:`Token` objects.

    The lexer is single-use: create one per source text and call
    :meth:`tokenize`.  The returned list always ends with an ``EOF`` token
    whose span is the end of the input.
    """

    def __init__(self, source: str) -> None:
        if not isinstance(source, str):
            raise ExpressionError(f"expression must be a string, not {type(source).__name__}")
        self.source = source
        self.pos = 0
        self.length = len(source)

    def error(self, message: str, position: int, *, end: int | None = None, hint: str | None = None) -> ExpressionError:
        return make_error(message, self.source, position, end=end, hint=hint)

    def tokenize(self) -> list[Token]:
        """Return every token of the source, terminated by an ``EOF`` token."""
        tokens = list(self._scan())
        tokens.append(Token(TokenKind.EOF, None, self.length, self.length, ""))
        return tokens

    def _scan(self) -> Iterator[Token]:
        source = self.source
        while True:
            self._skip_whitespace()
            if self.pos >= self.length:
                return
            ch = source[self.pos]
            if ch.isdigit() or (ch == "." and self._peek(1).isdigit()):
                yield self._number()
            elif ch in ("'", '"'):
                yield self._string(ch)
            elif ch == "`":
                yield self._quoted_identifier()
            elif _is_ident_start(ch):
                yield self._word()
            elif ch == "$":
                yield self._parameter()
            else:
                yield self._operator()
