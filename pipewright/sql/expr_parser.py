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

    def unexpected(self, expected: str) -> NoReturn:
        self.error(f"expected {expected}, got {self.current.describe()}")

    def at_keyword(self, *words: str) -> bool:
        return self.current.is_keyword(*words)

    def at_word(self, *words: str) -> bool:
        return self.current.is_word(*words)

    def at_op(self, *ops: str) -> bool:
        return self.current.is_op(*ops)

    def accept_keyword(self, *words: str) -> Token | None:
        return self.advance() if self.at_keyword(*words) else None

    def accept_word(self, *words: str) -> Token | None:
        return self.advance() if self.at_word(*words) else None

    def accept_op(self, *ops: str) -> Token | None:
        return self.advance() if self.at_op(*ops) else None

    def expect_keyword(self, word: str) -> Token:
        if not self.at_keyword(word):
            self.unexpected(word)
        return self.advance()

    def expect_word(self, word: str) -> Token:
        if not self.at_word(word):
            self.unexpected(word)
        return self.advance()

    def expect_op(self, op: str) -> Token:
        if not self.at_op(op):
            self.unexpected(repr(op))
        return self.advance()

    def expect_identifier(self, what: str = "an identifier") -> str:
        token = self.current
        if token.type is TokenType.IDENT:
            self.advance()
            return token.value
        if token.type is TokenType.KEYWORD:
            self.error(f"expected {what}, got reserved word {token.value}; quote it to use it as a name")
        self.unexpected(what)

    def expect_integer(self, what: str) -> int:
        token = self.current
        if token.type is TokenType.NUMBER and isinstance(token.value, int):
            self.advance()
            return token.value
        self.unexpected(what)

    def at_query_start(self, offset: int = 0) -> bool:
        token = self.peek(offset) if offset else self.current
        return token.is_keyword("SELECT", "WITH", "VALUES")

    @abc.abstractmethod
    def parse_query(self) -> Any:
        """Parse a full query; provided by the statement parser."""

    # -- expressions --------------------------------------------------------

    def parse_expr(self) -> Expr:
        """Parse one expression at the loosest precedence level."""
        return self._parse_or()

    def parse_expr_list(self) -> tuple[Expr, ...]:
        items = [self.parse_expr()]
        while self.accept_op(","):
            items.append(self.parse_expr())
        return tuple(items)

    def _parse_or(self) -> Expr:
        left = self._parse_and()
        while token := self.accept_keyword("OR"):
            left = BinaryOp("OR", left, self._parse_and(), pos=token.pos)
        return left

    def _parse_and(self) -> Expr:
        left = self._parse_not()
        while token := self.accept_keyword("AND"):
            left = BinaryOp("AND", left, self._parse_not(), pos=token.pos)
        return left

    def _parse_not(self) -> Expr:
        token = self.accept_keyword("NOT")
        if token is None:
            return self._parse_predicate()
        operand = self._parse_not()
        if isinstance(operand, Exists) and not operand.negated:
            return Exists(operand.query, negated=True, pos=token.pos)
        return UnaryOp("NOT", operand, pos=token.pos)

    def _parse_predicate(self) -> Expr:
        left = self._parse_concat()
        while True:
            token = self.current
            if token.type is TokenType.OP and token.value in _COMPARISON:
                self.advance()
                left = BinaryOp(_COMPARISON[token.value], left, self._parse_concat(), pos=token.pos)
            elif token.is_keyword("IS"):
                left = self._parse_is(left)
            elif token.is_keyword("NOT") and self.peek().is_keyword("IN", "BETWEEN", "LIKE", "ILIKE"):
                self.advance()
                left = self._parse_postfix_predicate(left, negated=True)
            elif token.is_keyword("IN", "BETWEEN", "LIKE", "ILIKE"):
                left = self._parse_postfix_predicate(left, negated=False)
            else:
                return left
