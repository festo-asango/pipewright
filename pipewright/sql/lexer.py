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
