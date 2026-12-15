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

    def _parse_is(self, operand: Expr) -> Expr:
        start = self.expect_keyword("IS")
        negated = self.accept_keyword("NOT") is not None
        self.expect_keyword("NULL")
        return IsNull(operand, negated, pos=start.pos)

    def _parse_postfix_predicate(self, operand: Expr, negated: bool) -> Expr:
        token = self.advance()
        if token.is_keyword("IN"):
            self.expect_op("(")
            if self.at_query_start():
                query = self.parse_query()
                self.expect_op(")")
                return InSubquery(operand, query, negated, pos=token.pos)
            items = self.parse_expr_list()
            self.expect_op(")")
            return InList(operand, items, negated, pos=token.pos)
        if token.is_keyword("BETWEEN"):
            low = self._parse_concat()
            self.expect_keyword("AND")
            high = self._parse_concat()
            return Between(operand, low, high, negated, pos=token.pos)
        pattern = self._parse_concat()
        escape = self._parse_concat() if self.accept_keyword("ESCAPE") else None
        return Like(operand, pattern, negated, token.is_keyword("ILIKE"), escape, pos=token.pos)

    def _parse_concat(self) -> Expr:
        left = self._parse_additive()
        while token := self.accept_op("||"):
            left = BinaryOp("||", left, self._parse_additive(), pos=token.pos)
        return left

    def _parse_additive(self) -> Expr:
        left = self._parse_multiplicative()
        while token := self.accept_op("+", "-"):
            left = BinaryOp(token.value, left, self._parse_multiplicative(), pos=token.pos)
        return left

    def _parse_multiplicative(self) -> Expr:
        left = self._parse_unary()
        while token := self.accept_op("*", "/", "%"):
            left = BinaryOp(token.value, left, self._parse_unary(), pos=token.pos)
        return left

    def _parse_unary(self) -> Expr:
        token = self.accept_op("-", "+")
        if token is None:
            return self._parse_cast_suffix()
        operand = self._parse_unary()
        if token.value == "+":
            return operand
        if isinstance(operand, Literal) and isinstance(operand.value, (int, float)) and not isinstance(operand.value, bool):
            return Literal(-operand.value, operand.dtype, pos=token.pos)
        return UnaryOp("-", operand, pos=token.pos)

    def _parse_cast_suffix(self) -> Expr:
        expr = self._parse_primary()
        while token := self.accept_op("::"):
            type_name, dtype = self.parse_type_name()
            expr = Cast(expr, dtype, type_name, pos=token.pos)
        return expr

    def parse_type_name(self) -> tuple[str, DataType]:
        """Parse a type such as ``INTEGER``, ``VARCHAR(20)`` or ``DOUBLE PRECISION``."""
        start = self.current
        if start.type not in (TokenType.IDENT, TokenType.KEYWORD):
            self.unexpected("a type name")
        words = [str(self.advance().value)]
        upper = words[0].upper()
        follow = _MULTIWORD_TYPES.get(upper, ())
        if follow and self.at_word(*follow):
            words.append(str(self.advance().value))
        name = " ".join(words)
        if self.accept_op("("):
            sizes = [str(self.expect_integer("a type size"))]
            while self.accept_op(","):
                sizes.append(str(self.expect_integer("a type size")))
            self.expect_op(")")
            name += "(" + ", ".join(sizes) + ")"
        try:
            return name.upper(), resolve_type_name(name)
        except QueryError as exc:
            raise QueryError(exc.message, source=self.sql, position=start.pos) from None

    def _parse_primary(self) -> Expr:
        token = self.current
        kind = token.type
        if kind is TokenType.NUMBER:
            self.advance()
            return literal(token.value, pos=token.pos)
        if kind is TokenType.STRING:
            self.advance()
            return Literal(token.value, DataType.STRING, pos=token.pos)
        if kind is TokenType.PARAM:
            self.advance()
            if token.value is None:
                self.positional_params += 1
                return Parameter(index=self.positional_params - 1, pos=token.pos)
            return Parameter(name=token.value, pos=token.pos)
        if kind is TokenType.OP and token.value == "(":
            return self._parse_parenthesized()
        if kind is TokenType.OP and token.value == "*":
            self.error("'*' is only allowed in a select list or COUNT(*)")
        if kind is TokenType.KEYWORD:
            return self._parse_keyword_primary(token)
        if kind is TokenType.IDENT:
            return self._parse_identifier_primary(token)
        self.unexpected("an expression")

    def _parse_parenthesized(self) -> Expr:
        start = self.expect_op("(")
        if self.at_query_start():
            query = self.parse_query()
            self.expect_op(")")
            return ScalarSubquery(query, pos=start.pos)
        expr = self.parse_expr()
        if self.at_op(","):
            self.error("row value constructors are not supported")
        self.expect_op(")")
        return expr

    def _parse_keyword_primary(self, token: Token) -> Expr:
        word = token.value
        if word in ("TRUE", "FALSE"):
            self.advance()
            return Literal(word == "TRUE", DataType.BOOL, pos=token.pos)
        if word == "NULL":
            self.advance()
            return Literal(None, DataType.NULL, pos=token.pos)
        if word == "CASE":
            return self._parse_case()
        if word == "CAST":
            self.advance()
            self.expect_op("(")
            operand = self.parse_expr()
            self.expect_keyword("AS")
            type_name, dtype = self.parse_type_name()
            self.expect_op(")")
            return Cast(operand, dtype, type_name, pos=token.pos)
        if word == "EXISTS":
            self.advance()
            self.expect_op("(")
            query = self.parse_query()
            self.expect_op(")")
            return Exists(query, pos=token.pos)
        if word in _KEYWORD_FUNCTIONS and self.peek().is_op("("):
            self.advance()
            return self._parse_function(word.lower(), token)
        self.unexpected("an expression")

    def _parse_identifier_primary(self, token: Token) -> Expr:
        upper = token.value.upper() if not token.quoted else ""
        following = self.peek()
        if upper in _TYPED_LITERALS and following.type is TokenType.STRING:
            self.advance()
            self.advance()
            return self._typed_literal(_TYPED_LITERALS[upper], following)
        self.advance()
        if self.at_op("(") and not token.quoted:
            return self._parse_function(token.value.lower(), token)
        if upper in _NILADIC:
            return FunctionCall(upper.lower(), pos=token.pos)
        parts = [token.value]
        while self.at_op("."):
            self.advance()
            if self.accept_op("*"):
                if len(parts) > 1:
                    self.error("'*' may only follow a single table name", token)
                return Star(parts[0], pos=token.pos)
            parts.append(self.expect_identifier("a column name"))
        if len(parts) > 3:
            self.error(f"too many name parts in {'.'.join(parts)!r}", token)
        return ColumnRef(tuple(parts), pos=token.pos)

    def _typed_literal(self, dtype: DataType, token: Token) -> Literal:
        parsers = {DataType.DATE: parse_date, DataType.DATETIME: parse_datetime, DataType.TIME: parse_time}
        try:
            value: _dt.date | _dt.time = parsers[dtype](token.value)
        except TypeCoercionError:
            self.error(f"invalid {dtype.value} literal {token.value!r}", token)
        return Literal(value, dtype, pos=token.pos)

    def _parse_case(self) -> Expr:
        start = self.expect_keyword("CASE")
        operand = None if self.at_keyword("WHEN") else self.parse_expr()
        whens = []
        while when := self.accept_keyword("WHEN"):
            condition = self.parse_expr()
            self.expect_keyword("THEN")
            whens.append(WhenClause(condition, self.parse_expr(), pos=when.pos))
        if not whens:
            self.unexpected("WHEN")
        default = self.parse_expr() if self.accept_keyword("ELSE") else None
        self.expect_keyword("END")
        return Case(operand, tuple(whens), default, pos=start.pos)

    # -- function calls -------------------------------------------------------

    def _parse_function(self, name: str, token: Token) -> Expr:
        self.expect_op("(")
        if name == "extract":
            return self._parse_extract(token)
        distinct = False
        star = False
        args: tuple[Expr, ...] = ()
        if self.accept_op("*"):
            star = True
        elif not self.at_op(")"):
            if self.accept_keyword("DISTINCT"):
                distinct = True
            else:
                self.accept_keyword("ALL")
            args = self.parse_expr_list()
        self.expect_op(")")
        window = self._parse_window_spec() if self.accept_keyword("OVER") else None
        return FunctionCall(name, args, distinct, star, window, pos=token.pos)

    def _parse_extract(self, token: Token) -> Expr:
        """Parse the rest of ``EXTRACT(field FROM value)`` into a ``date_part`` call."""
        if self.current.type not in (TokenType.IDENT, TokenType.STRING):
            self.unexpected("a date part name")
        field = str(self.advance().value).lower()
        self.expect_keyword("FROM")
        value = self.parse_expr()
        self.expect_op(")")
        return FunctionCall("date_part", (Literal(field, DataType.STRING), value), pos=token.pos)

    def _parse_window_spec(self) -> WindowSpec:
        self.expect_op("(")
        partition: tuple[Expr, ...] = ()
        order: tuple[SortItem, ...] = ()
        if self.accept_keyword("PARTITION"):
            self.expect_keyword("BY")
            partition = self.parse_expr_list()
        if self.accept_keyword("ORDER"):
            self.expect_keyword("BY")
            order = self.parse_sort_items()
        self.expect_op(")")
        return WindowSpec(partition, order)

    def parse_sort_items(self) -> tuple[SortItem, ...]:
        """Parse ``expr [ASC|DESC] [NULLS FIRST|LAST], ...``."""
        items = []
        while True:
            expr = self.parse_expr()
            descending = False
            if self.accept_keyword("DESC"):
                descending = True
            else:
                self.accept_keyword("ASC")
            nulls_first = None
            if self.accept_word("NULLS"):
                if self.accept_word("FIRST"):
                    nulls_first = True
                else:
                    self.expect_word("LAST")
                    nulls_first = False
            items.append(SortItem(expr, descending, nulls_first, pos=expr.pos))
            if not self.accept_op(","):
                return tuple(items)
