"""Token definitions for the expression lexer.

A token records its kind, its decoded value, the raw source text and the
half-open character span ``[start, end)`` it was read from, so that every
later stage (parser, type checker, evaluator) can point back at the exact
place in the source that caused a problem.
"""

from __future__ import annotations

import dataclasses
import enum
from typing import Any


class TokenKind(enum.Enum):
    """Lexical categories produced by :class:`~pipewright.expr.lexer.Lexer`."""

    INTEGER = "integer"
    FLOAT = "float"
    STRING = "string"
    IDENTIFIER = "identifier"
    QUOTED_IDENTIFIER = "quoted identifier"
    KEYWORD = "keyword"
    OPERATOR = "operator"
    PARAMETER = "parameter"
    EOF = "end of expression"


#: Words with a grammatical role.  They are matched case-insensitively and
#: stored lower-cased in :attr:`Token.value`.
KEYWORDS: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "not",
        "is",
        "null",
        "true",
        "false",
        "in",
        "between",
        "like",
        "ilike",
        "case",
        "when",
        "then",
        "else",
        "end",
        "as",
        "distinct",
        "from",
    }
)

#: Keywords that can never be used as a bare column name because they start
#: an expression of their own.  Every other keyword is accepted as a column
#: name where an operand is expected (``end - start`` is valid).
PREFIX_KEYWORDS: frozenset[str] = frozenset({"not", "null", "true", "false", "case"})

#: Identifiers that introduce a typed literal when followed by a string,
#: e.g. ``date '2024-01-31'``.  Elsewhere they are ordinary identifiers.
TYPED_LITERAL_PREFIXES: frozenset[str] = frozenset({"date", "timestamp", "time", "interval"})

#: Multi-character operators, longest first so the lexer can match greedily.
MULTI_CHAR_OPERATORS: tuple[str, ...] = (
    "!~*",
    "==",
    "!=",
    "<>",
    "<=",
    ">=",
    "||",
    "::",
    "~*",
    "!~",
)

#: Single-character operators and punctuation.
SINGLE_CHAR_OPERATORS: frozenset[str] = frozenset("+-*/%<>=~()[],.")

COMPARISON_OPERATORS: frozenset[str] = frozenset({"=", "==", "!=", "<>", "<", "<=", ">", ">="})
REGEX_OPERATORS: frozenset[str] = frozenset({"~", "~*", "!~", "!~*"})


@dataclasses.dataclass(frozen=True, slots=True)
class Token:
    """A lexical token.

    ``value`` holds the decoded payload: an ``int``/``float`` for numbers, the
    unescaped text for strings, the name for identifiers, the lower-cased word
    for keywords and the operator text for operators.  ``text`` is the raw
    source slice.
    """

    kind: TokenKind
    value: Any
    start: int
    end: int
    text: str = ""

    def is_op(self, *ops: str) -> bool:
        """True if this is an operator token matching one of ``ops`` (or any, if empty)."""
        return self.kind is TokenKind.OPERATOR and (not ops or self.value in ops)

    def is_keyword(self, *words: str) -> bool:
        """True if this is a keyword token matching one of ``words`` (or any, if empty)."""
        return self.kind is TokenKind.KEYWORD and (not words or self.value in words)

    def is_word(self, *words: str) -> bool:
        """True for identifiers or keywords whose lower-cased text is in ``words``."""
        if self.kind not in (TokenKind.IDENTIFIER, TokenKind.KEYWORD):
            return False
        return not words or str(self.value).lower() in words

    @property
    def is_literal(self) -> bool:
        return self.kind in (TokenKind.INTEGER, TokenKind.FLOAT, TokenKind.STRING)

    def describe(self) -> str:
        """Human readable description used in error messages."""
        if self.kind is TokenKind.EOF:
            return "end of expression"
        if self.kind is TokenKind.STRING:
            return f"string {self.text}"
        if self.kind in (TokenKind.INTEGER, TokenKind.FLOAT):
            return f"number {self.text}"
        if self.kind is TokenKind.KEYWORD:
            return f"keyword {self.text!r}"
        if self.kind is TokenKind.OPERATOR:
            return repr(self.text)
        if self.kind is TokenKind.PARAMETER:
            return f"parameter {self.text}"
        return f"identifier {self.text!r}"

    def __repr__(self) -> str:
        return f"Token({self.kind.name}, {self.value!r}, {self.start}:{self.end})"
