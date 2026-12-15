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

    def _peek(self, offset: int = 0) -> str:
        index = self.pos + offset
        return self.source[index] if index < self.length else ""

    def _skip_whitespace(self) -> None:
        while self.pos < self.length and self.source[self.pos].isspace():
            self.pos += 1

    def _digits(self, *, allow_underscore: bool = True) -> str:
        """Consume a run of digits (with single ``_`` separators) and return it."""
        start = self.pos
        source = self.source
        while self.pos < self.length:
            ch = source[self.pos]
            if ch.isdigit():
                self.pos += 1
            elif ch == "_" and allow_underscore and self.pos > start and self._peek(1).isdigit():
                self.pos += 1
            else:
                break
        return source[start:self.pos]

    def _number(self) -> Token:
        start = self.pos
        is_float = False
        self._digits()
        if self._peek() == ".":
            is_float = True
            self.pos += 1
            self._digits()
        if self._peek() in ("e", "E"):
            mark = self.pos
            self.pos += 1
            if self._peek() in ("+", "-"):
                self.pos += 1
            if not self._peek().isdigit():
                raise self.error(
                    "malformed exponent in number literal",
                    mark,
                    end=self.pos,
                    hint="write the exponent as e.g. 1e-3 or 2.5E10",
                )
            self._digits(allow_underscore=False)
            is_float = True
        if self.pos < self.length and _is_ident_part(self.source[self.pos]):
            bad_end = self.pos
            while bad_end < self.length and _is_ident_part(self.source[bad_end]):
                bad_end += 1
            raise self.error(
                f"invalid number literal {self.source[start:bad_end]!r}",
                start,
                end=bad_end,
                hint="identifiers cannot start with a digit; quote them with back ticks",
            )
        text = self.source[start:self.pos]
        cleaned = text.replace("_", "")
        if is_float:
            return Token(TokenKind.FLOAT, float(cleaned), start, self.pos, text)
        return Token(TokenKind.INTEGER, int(cleaned), start, self.pos, text)

    def _string(self, quote: str) -> Token:
        start = self.pos
        self.pos += 1
        source = self.source
        parts: list[str] = []
        while True:
            if self.pos >= self.length:
                raise self.error(
                    "unterminated string literal",
                    start,
                    end=self.length,
                    hint=f"add a closing {quote} quote",
                )
            ch = source[self.pos]
            if ch == quote:
                if self._peek(1) == quote:
                    parts.append(quote)
                    self.pos += 2
                    continue
                self.pos += 1
                break
            if ch == "\\":
                parts.append(self._escape())
                continue
            parts.append(ch)
            self.pos += 1
        return Token(TokenKind.STRING, "".join(parts), start, self.pos, source[start:self.pos])

    def _escape(self) -> str:
        """Decode the escape sequence starting at the backslash under ``pos``."""
        start = self.pos
        nxt = self._peek(1)
        if not nxt:
            raise self.error("unterminated escape sequence at end of string", start)
        if nxt in _HEX_ESCAPES:
            width = _HEX_ESCAPES[nxt]
            digits = self.source[self.pos + 2:self.pos + 2 + width]
            if len(digits) != width or any(c not in "0123456789abcdefABCDEF" for c in digits):
                raise self.error(
                    f"invalid \\{nxt} escape: expected {width} hexadecimal digits",
                    start,
                    end=min(self.length, self.pos + 2 + width),
                )
            code = int(digits, 16)
            if code > 0x10FFFF:
                raise self.error(f"escape \\{nxt}{digits} is outside the unicode range", start)
            self.pos += 2 + width
            return chr(code)
        if nxt in _OCTAL_DIGITS and (nxt != "0" or self._peek(2) in _OCTAL_DIGITS):
            end = self.pos + 1
            while end < self.length and end - self.pos <= 3 and self.source[end] in _OCTAL_DIGITS:
                end += 1
            code = int(self.source[self.pos + 1:end], 8)
            self.pos = end
            return chr(code)
        if nxt in _SIMPLE_ESCAPES:
            self.pos += 2
            return _SIMPLE_ESCAPES[nxt]
        # Unknown escape: keep it verbatim (important for regex patterns).
        self.pos += 2
        return "\\" + nxt

    def _quoted_identifier(self) -> Token:
        start = self.pos
        self.pos += 1
        parts: list[str] = []
        while True:
            if self.pos >= self.length:
                raise self.error("unterminated quoted identifier", start, end=self.length, hint="add a closing back tick")
            ch = self.source[self.pos]
            if ch == "`":
                if self._peek(1) == "`":
                    parts.append("`")
                    self.pos += 2
                    continue
                self.pos += 1
                break
            parts.append(ch)
            self.pos += 1
        name = "".join(parts)
        if not name:
            raise self.error("empty quoted identifier", start, end=self.pos)
        return Token(TokenKind.QUOTED_IDENTIFIER, name, start, self.pos, self.source[start:self.pos])

    def _word(self) -> Token:
        start = self.pos
        while self.pos < self.length and _is_ident_part(self.source[self.pos]):
            self.pos += 1
        text = self.source[start:self.pos]
        lowered = text.lower()
        if lowered in KEYWORDS:
            return Token(TokenKind.KEYWORD, lowered, start, self.pos, text)
        return Token(TokenKind.IDENTIFIER, text, start, self.pos, text)

    def _parameter(self) -> Token:
        start = self.pos
        self.pos += 1
        if self.pos >= self.length or not _is_ident_start(self.source[self.pos]):
            raise self.error("expected a parameter name after '$'", start, hint="write parameters as $name")
        while self.pos < self.length and _is_ident_part(self.source[self.pos]):
            self.pos += 1
        text = self.source[start:self.pos]
        return Token(TokenKind.PARAMETER, text[1:], start, self.pos, text)

    def _operator(self) -> Token:
        start = self.pos
        source = self.source
        for op in MULTI_CHAR_OPERATORS:
            if source.startswith(op, start):
                self.pos += len(op)
                return Token(TokenKind.OPERATOR, op, start, self.pos, op)
        ch = source[start]
        if ch in SINGLE_CHAR_OPERATORS:
            self.pos += 1
            return Token(TokenKind.OPERATOR, ch, start, self.pos, ch)
        hint = None
        if ch == "!":
            hint = "use 'not' for negation or '!=' for inequality"
        elif ch == "&":
            hint = "use 'and' to combine conditions"
        elif ch == "|":
            hint = "use 'or' to combine conditions or '||' to concatenate"
        elif ch == ";":
            hint = "an expression cannot contain statements"
        raise self.error(f"unexpected character {ch!r}", start, hint=hint)


def tokenize(source: str) -> list[Token]:
    """Tokenize ``source``; the result always ends with an ``EOF`` token."""
    return Lexer(source).tokenize()
