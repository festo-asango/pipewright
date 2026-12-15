"""Pratt (top-down operator precedence) parser for row expressions.

Binding powers, loosest first::

    10  or
    20  and
    30  not                          (prefix)
    40  is [not] null|true|false|distinct from
    50  = == != <> < <= > >=         (non-associative)
    60  [not] in, [not] between, [not] like, [not] ilike, ~ ~* !~ !~*
    70  ||
    80  + -
    90  * / %
    100 unary - +                    (prefix)
    110 a.b  a[i]  a::type           (postfix)

Operands are named parameters (``$name``), literals (numbers, strings, ``true``, ``false``, ``null``, typed
literals such as ``date '2024-01-01'`` and ``interval '5 minutes'``), column
names (bare or back-ticked), function calls, ``cast(x as type)``,
``try_cast(...)``, list literals ``[1, 2]``, ``case`` expressions and
parenthesised sub-expressions.
"""

from __future__ import annotations

from typing import Callable

from ..core.errors import ExpressionError, TypeCoercionError
from ..core.types import DataType
from .diagnostics import make_error
from .lexer import tokenize
from .literals import parse_typed_literal
from .nodes import (
    Between,
    BinaryOp,
    BoolOp,
    Call,
    Case,
    Cast,
    Column,
    Comparison,
    Index,
    InList,
    IsBool,
    IsDistinct,
    IsNull,
    Like,
    ListExpr,
    Literal,
    Member,
    Node,
    Not,
    Parameter,
    RegexMatch,
    Unary,
    When,
)
from .tokens import COMPARISON_OPERATORS, PREFIX_KEYWORDS, REGEX_OPERATORS, TYPED_LITERAL_PREFIXES, Token, TokenKind

BP_OR = 10
BP_AND = 20
BP_NOT = 30
BP_IS = 40
BP_COMPARE = 50
BP_PREDICATE = 60
BP_CONCAT = 70
BP_ADD = 80
BP_MUL = 90
BP_UNARY = 100
BP_POSTFIX = 110

_OPERATOR_BP: dict[str, int] = {
    "||": BP_CONCAT,
    "+": BP_ADD,
    "-": BP_ADD,
    "*": BP_MUL,
    "/": BP_MUL,
    "%": BP_MUL,
    ".": BP_POSTFIX,
    "[": BP_POSTFIX,
    "::": BP_POSTFIX,
    **{op: BP_COMPARE for op in COMPARISON_OPERATORS},
    **{op: BP_PREDICATE for op in REGEX_OPERATORS},
}
_KEYWORD_BP: dict[str, int] = {
    "or": BP_OR,
    "and": BP_AND,
    "is": BP_IS,
    "in": BP_PREDICATE,
    "between": BP_PREDICATE,
    "like": BP_PREDICATE,
    "ilike": BP_PREDICATE,
}
_NORMALISED_COMPARISON = {"==": "=", "<>": "!="}
#: Maximum nesting depth accepted, guarding against pathological input.
MAX_DEPTH = 200
