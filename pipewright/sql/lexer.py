"""Tokenizer for the SQL dialect understood by :mod:`pipewright.sql`.

Recognises case-insensitive reserved keywords, identifiers (including
``"double quoted"`` and ```back quoted``` ones), ``'strings'`` where ``''``
encodes one quote, numbers, operators, ``:name`` and ``?`` parameters, and
skips ``--`` and ``/* */`` comments.  Words that are special only in some
positions (``NULLS``, ``FIRST``, ``DATE`` ...) are lexed as identifiers so
they stay usable as column names.  Errors are :class:`QueryError` instances
carrying the offending position.
"""

from __future__ import annotations

import dataclasses
import enum
import re
from typing import Any

from ..core.errors import QueryError

__all__ = ["KEYWORDS", "Token", "TokenType", "quote_identifier", "tokenize"]


class TokenType(enum.Enum):
    """Lexical categories produced by :func:`tokenize`."""

    KEYWORD = "keyword"
    IDENT = "identifier"
    STRING = "string"
    NUMBER = "number"
    PARAM = "parameter"
    OP = "operator"
    EOF = "end of input"


#: Reserved words; they cannot be used as unquoted identifiers.
KEYWORDS: frozenset[str] = frozenset(
    """
    ALL AND AS ASC BETWEEN BY CASE CAST CREATE CROSS DELETE DESC DISTINCT DROP ELSE END
    ESCAPE EXCEPT EXISTS EXPLAIN FALSE FROM FULL GROUP HAVING ILIKE IN INNER INSERT
    INTERSECT INTO IS JOIN LEFT LIKE LIMIT NOT NULL OFFSET ON OR ORDER OUTER OVER
    PARTITION RIGHT SELECT SET TABLE THEN TRUE UNION UPDATE USING VALUES WHEN WHERE WITH
    """.split()
)

# Longest operators first so that ``<=`` wins over ``<``.
_OPERATORS: tuple[str, ...] = (
    "<>", "!=", "<=", ">=", "==", "||", "::",
    "+", "-", "*", "/", "%", "=", "<", ">", "(", ")", ",", ".", ";",
)

_NUMBER_RE = re.compile(r"(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")
_IDENT_RE = re.compile(r"[^\W\d][\w$]*")
_PLAIN_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclasses.dataclass(frozen=True, slots=True)
class Token:
    """A lexical token.

    ``value`` is the normalised payload: upper-cased text for keywords, the
    name for identifiers, the unescaped text for strings, an ``int`` or
    ``float`` for numbers and the parameter name (``None`` for ``?``) for
    parameters.  ``quoted`` marks identifiers written in quotes.
    """

    type: TokenType
    value: Any
    pos: int
    end: int
    quoted: bool = False

    def is_keyword(self, *words: str) -> bool:
        return self.type is TokenType.KEYWORD and (not words or self.value in words)

    def is_op(self, *ops: str) -> bool:
        return self.type is TokenType.OP and (not ops or self.value in ops)

    def is_word(self, *words: str) -> bool:
        """True for a keyword or unquoted identifier spelled like one of ``words``."""
        if self.type is TokenType.KEYWORD:
            return self.value in words
        if self.type is TokenType.IDENT and not self.quoted:
            return self.value.upper() in words
        return False

    def describe(self) -> str:
        """Human-readable rendering for error messages."""
        if self.type is TokenType.EOF:
            return "end of input"
        if self.type is TokenType.STRING:
            return f"string {self.value!r}"
        if self.type is TokenType.PARAM:
            return "parameter ?" if self.value is None else f"parameter :{self.value}"
        return repr(str(self.value))


def tokenize(sql: str) -> list[Token]:
    """Split ``sql`` into tokens, ending with a single ``EOF`` token."""
    if not isinstance(sql, str):
        raise QueryError(f"SQL text must be a string, got {type(sql).__name__}")
    tokens: list[Token] = []
    pos = 0
    length = len(sql)
    while pos < length:
        char = sql[pos]
        if char.isspace():
            pos += 1
            continue
        if sql.startswith("--", pos):
            newline = sql.find("\n", pos)
            pos = length if newline == -1 else newline + 1
            continue
        if sql.startswith("/*", pos):
            close = sql.find("*/", pos + 2)
            if close == -1:
                raise QueryError("unterminated block comment", source=sql, position=pos)
            pos = close + 2
            continue
        if char == "'":
            value, end = _read_quoted(sql, pos, "'", "string literal")
            tokens.append(Token(TokenType.STRING, value, pos, end))
            pos = end
            continue
        if char in "\"`":
            value, end = _read_quoted(sql, pos, char, "quoted identifier")
            if not value:
                raise QueryError("empty quoted identifier", source=sql, position=pos)
            tokens.append(Token(TokenType.IDENT, value, pos, end, quoted=True))
            pos = end
            continue
        if char.isdigit() or (char == "." and pos + 1 < length and sql[pos + 1].isdigit()):
            match = _NUMBER_RE.match(sql, pos)
            assert match is not None
            text = match.group()
            end = match.end()
            if end < length and (sql[end].isalpha() or sql[end] == "_"):
                raise QueryError(f"invalid number {sql[pos:end + 1]!r}", source=sql, position=pos)
            number: int | float = int(text) if text.isdigit() else float(text)
            tokens.append(Token(TokenType.NUMBER, number, pos, end))
            pos = end
            continue
        if char == "?":
            tokens.append(Token(TokenType.PARAM, None, pos, pos + 1))
            pos += 1
            continue
        if char == ":" and not sql.startswith("::", pos):
            match = _IDENT_RE.match(sql, pos + 1)
            if match is None:
                raise QueryError("expected a parameter name after ':'", source=sql, position=pos)
            tokens.append(Token(TokenType.PARAM, match.group(), pos, match.end()))
            pos = match.end()
            continue
        match = _IDENT_RE.match(sql, pos)
        if match is not None:
            word = match.group()
            upper = word.upper()
            if upper in KEYWORDS:
                tokens.append(Token(TokenType.KEYWORD, upper, pos, match.end()))
            else:
                tokens.append(Token(TokenType.IDENT, word, pos, match.end()))
            pos = match.end()
            continue
        for op in _OPERATORS:
            if sql.startswith(op, pos):
                tokens.append(Token(TokenType.OP, op, pos, pos + len(op)))
                pos += len(op)
                break
        else:
            raise QueryError(f"unexpected character {char!r}", source=sql, position=pos)
    tokens.append(Token(TokenType.EOF, None, length, length))
    return tokens


def _read_quoted(sql: str, start: int, quote: str, what: str) -> tuple[str, int]:
    """Read a quoted token starting at ``start``; a doubled quote escapes itself."""
    parts: list[str] = []
    pos = start + 1
    while True:
        close = sql.find(quote, pos)
        if close == -1:
            raise QueryError(f"unterminated {what}", source=sql, position=start)
        parts.append(sql[pos:close])
        if sql.startswith(quote * 2, close):
            parts.append(quote)
            pos = close + 2
            continue
        return "".join(parts), close + 1


def quote_identifier(name: str) -> str:
    """Render ``name`` as an identifier, quoting it only when necessary."""
    if _PLAIN_IDENT_RE.match(name) and name.upper() not in KEYWORDS:
        return name
    return '"' + name.replace('"', '""') + '"'


def quote_string(text: str) -> str:
    """Render ``text`` as a single-quoted SQL string literal."""
    return "'" + text.replace("'", "''") + "'"
