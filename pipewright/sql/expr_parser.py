"""Recursive-descent parser for SQL expressions.

:class:`ExpressionParser` owns the token cursor and the expression grammar;
:class:`pipewright.sql.parser.Parser` adds statements.  Precedence, from
loosest to tightest: ``OR``, ``AND``, ``NOT``, comparisons and ``IS``/``IN``/
``BETWEEN``/``LIKE``, ``||``, ``+ -``, ``* / %``, unary ``+ -``, ``::type``.
"""

from __future__ import annotations

import abc
import datetime as _dt
from typing import Any, NoReturn

from ..core.errors import QueryError, TypeCoercionError
from ..core.types import DataType, parse_date, parse_datetime, parse_time
from .ast import (
    Between,
    BinaryOp,
    Case,
    Cast,
    ColumnRef,
    Exists,
    Expr,
    FunctionCall,
    InList,
    InSubquery,
    IsNull,
    Like,
    Literal,
    Parameter,
    ScalarSubquery,
    SortItem,
    Star,
    UnaryOp,
    WhenClause,
    WindowSpec,
    literal,
)
from .lexer import Token, TokenType, tokenize
from .sqltypes import resolve_type_name

__all__ = ["ExpressionParser"]

_COMPARISON = {"=": "=", "==": "=", "<>": "<>", "!=": "<>", "<": "<", "<=": "<=", ">": ">", ">=": ">="}
_TYPED_LITERALS = {"DATE": DataType.DATE, "TIMESTAMP": DataType.DATETIME, "DATETIME": DataType.DATETIME, "TIME": DataType.TIME}
_MULTIWORD_TYPES = {
    "DOUBLE": ("PRECISION",),
    "CHARACTER": ("VARYING",),
    "CHAR": ("VARYING",),
}
# Functions callable without parentheses, as in standard SQL.
_NILADIC = {"CURRENT_DATE", "CURRENT_TIMESTAMP", "CURRENT_TIME", "LOCALTIMESTAMP", "LOCALTIME"}
# Keywords that may still name a function when followed by "(".
_KEYWORD_FUNCTIONS = {"LEFT", "RIGHT"}


class ExpressionParser(abc.ABC):
    """Token cursor plus the expression grammar."""

    def __init__(self, sql: str) -> None:
        self.sql = sql
        self.tokens: list[Token] = tokenize(sql)
        self.index = 0
        self.positional_params = 0

    # -- cursor helpers ---------------------------------------------------

    @property
    def current(self) -> Token:
        return self.tokens[self.index]

    def peek(self, offset: int = 1) -> Token:
        return self.tokens[min(self.index + offset, len(self.tokens) - 1)]

    def advance(self) -> Token:
        token = self.tokens[self.index]
        if token.type is not TokenType.EOF:
            self.index += 1
        return token

    def error(self, message: str, token: Token | None = None) -> NoReturn:
        token = token or self.current
        raise QueryError(message, source=self.sql, position=token.pos)
