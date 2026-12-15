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
