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


class Parser:
    """Parses one expression from a token list.

    Use :func:`parse` for the common case.  The parser records every column
    name it encounters in :attr:`columns` (in order of first appearance).
    """

    def __init__(self, source: str, tokens: list[Token] | None = None) -> None:
        self.source = source
        self.tokens = tokens if tokens is not None else tokenize(source)
        self.index = 0
        self.depth = 0
        self.columns: list[str] = []

    # -- token helpers ---------------------------------------------------------

    @property
    def current(self) -> Token:
        return self.tokens[self.index]

    def peek(self, offset: int = 1) -> Token:
        index = min(self.index + offset, len(self.tokens) - 1)
        return self.tokens[index]

    def advance(self) -> Token:
        token = self.tokens[self.index]
        if token.kind is not TokenKind.EOF:
            self.index += 1
        return token

    def error(self, message: str, token: Token | None = None, *, hint: str | None = None) -> ExpressionError:
        token = token or self.current
        return make_error(message, self.source, token.start, end=token.end, hint=hint)

    def expect_op(self, op: str, context: str, opener: Token | None = None) -> Token:
        token = self.current
        if not token.is_op(op):
            hint = None
            if opener is not None:
                hint = f"the {opener.text!r} at position {opener.start} is never closed"
            raise self.error(f"expected {op!r} {context}, found {token.describe()}", hint=hint)
        return self.advance()

    def expect_keyword(self, word: str, context: str) -> Token:
        token = self.current
        if not token.is_keyword(word):
            raise self.error(f"expected {word!r} {context}, found {token.describe()}")
        return self.advance()

    # -- entry point ---------------------------------------------------------------

    def parse(self) -> Node:
        """Parse the whole token stream as one expression."""
        if self.current.kind is TokenKind.EOF:
            raise self.error("empty expression")
        node = self.expression()
        if self.current.kind is not TokenKind.EOF:
            token = self.current
            hint = None
            if token.kind in (TokenKind.IDENTIFIER, TokenKind.QUOTED_IDENTIFIER) or token.is_literal:
                hint = "operands must be joined by an operator; did you forget a comma or 'and'?"
            raise self.error(f"unexpected {token.describe()}", token, hint=hint)
        return node

    def expression(self, rbp: int = 0) -> Node:
        """Parse an expression whose operators all bind tighter than ``rbp``."""
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise self.error(f"expression is nested too deeply (more than {MAX_DEPTH} levels)")
        try:
            token = self.advance()
            left = self.prefix(token)
            while rbp < self.left_binding_power(self.current):
                left = self.infix(self.advance(), left)
            return left
        finally:
            self.depth -= 1

    def left_binding_power(self, token: Token) -> int:
        if token.kind is TokenKind.OPERATOR:
            return _OPERATOR_BP.get(token.value, 0)
        if token.kind is TokenKind.KEYWORD:
            if token.value == "not":
                nxt = self.peek()
                return BP_PREDICATE if nxt.is_keyword("in", "between", "like", "ilike") else 0
            return _KEYWORD_BP.get(token.value, 0)
        return 0

    # -- prefix positions ----------------------------------------------------------

    def prefix(self, token: Token) -> Node:
        kind = token.kind
        if kind in (TokenKind.INTEGER, TokenKind.FLOAT, TokenKind.STRING):
            return Literal(token.value, pos=token.start, end=token.end)
        if kind is TokenKind.QUOTED_IDENTIFIER:
            return self._column(token.value, token)
        if kind is TokenKind.PARAMETER:
            return Parameter(token.value, pos=token.start, end=token.end)
        if kind is TokenKind.IDENTIFIER:
            return self._identifier(token)
        if kind is TokenKind.KEYWORD:
            return self._keyword_prefix(token)
        if kind is TokenKind.OPERATOR:
            return self._operator_prefix(token)
        raise self.error("unexpected end of expression", token, hint="an operand is missing")

    def _keyword_prefix(self, token: Token) -> Node:
        word = token.value
        if word not in PREFIX_KEYWORDS:
            # Soft keywords (end, from, in, ...) are valid column names.
            return self._column(token.text, token)
        if word == "null":
            return Literal(None, pos=token.start, end=token.end)
        if word in ("true", "false"):
            return Literal(word == "true", pos=token.start, end=token.end)
        if word == "not":
            operand = self.expression(BP_NOT)
            return Not(operand, pos=token.start, end=operand.end)
        return self._case(token)

    def _operator_prefix(self, token: Token) -> Node:
        op = token.value
        if op in ("-", "+"):
            operand = self.expression(BP_UNARY)
            return Unary(op, operand, pos=token.start, end=operand.end)
        if op == "(":
            if self.current.is_op(")"):
                raise self.error("empty parentheses", self.current)
            inner = self.expression()
            closer = self.expect_op(")", "to close parenthesis", token)
            return inner.at(token.start, closer.end)
        if op == "[":
            items = self._comma_list("]", token, allow_empty=True, allow_trailing=True)
            return ListExpr(tuple(items), pos=token.start, end=self.tokens[self.index - 1].end)
        hint = None
        if op in COMPARISON_OPERATORS or op in ("*", "/", "%", "||"):
            hint = f"{op!r} needs an operand on its left"
        raise self.error(f"unexpected {token.describe()}", token, hint=hint)

    def _identifier(self, token: Token) -> Node:
        name = token.value
        lowered = name.lower()
        nxt = self.current
        if lowered in TYPED_LITERAL_PREFIXES and nxt.kind is TokenKind.STRING:
            self.advance()
            try:
                value = parse_typed_literal(lowered, nxt.value)
            except (ExpressionError, TypeCoercionError) as exc:
                raise make_error(
                    f"invalid {lowered} literal: {exc.message}",
                    self.source,
                    nxt.start,
                    end=nxt.end,
                    hint=exc.details.get("hint"),
                ) from None
            return Literal(value, pos=token.start, end=nxt.end)
        if nxt.is_op("("):
            if lowered in ("cast", "try_cast"):
                return self._cast(token, safe=lowered == "try_cast")
            return self._call(token)
        return self._column(name, token)

    def _column(self, name: str, token: Token) -> Column:
        if name not in self.columns:
            self.columns.append(name)
        return Column(name, pos=token.start, end=token.end)

    def _call(self, name_token: Token) -> Call:
        opener = self.advance()
        args = self._comma_list(")", opener, allow_empty=True, allow_trailing=False)
        end = self.tokens[self.index - 1].end
        return Call(name_token.value.lower(), tuple(args), pos=name_token.start, end=end)

    def _comma_list(self, closer: str, opener: Token, *, allow_empty: bool, allow_trailing: bool) -> list[Node]:
        items: list[Node] = []
        if self.current.is_op(closer):
            if not allow_empty:
                raise self.error(f"expected at least one value inside {opener.text}{closer}")
            self.advance()
            return items
        while True:
            items.append(self.expression())
            if self.current.is_op(","):
                comma = self.advance()
                if self.current.is_op(closer):
                    if not allow_trailing:
                        raise self.error("trailing comma is not allowed here", comma)
                    break
                continue
            break
        self.expect_op(closer, f"after list of {len(items)} item(s)", opener)
        return items

    def _cast(self, name_token: Token, *, safe: bool) -> Cast:
        opener = self.advance()
        operand = self.expression()
        self.expect_keyword("as", "in cast(... as type)")
        target = self._type_name()
        closer = self.expect_op(")", "to close cast", opener)
        return Cast(operand, target, safe, pos=name_token.start, end=closer.end)

    def _type_name(self) -> DataType:
        token = self.current
        if token.kind not in (TokenKind.IDENTIFIER, TokenKind.KEYWORD):
            raise self.error(f"expected a type name, found {token.describe()}")
        self.advance()
        try:
            dtype = DataType.parse(token.text)
        except TypeCoercionError:
            names = sorted({t.value for t in DataType} - {"null"})
            raise self.error(
                f"unknown type {token.text!r}",
                token,
                hint="known types: " + ", ".join(names),
            ) from None
        if self.current.is_op("("):
            # SQL type modifiers such as varchar(20) or decimal(10, 2) are accepted and ignored.
            opener = self.advance()
            while not self.current.is_op(")"):
                if self.current.kind is not TokenKind.INTEGER:
                    raise self.error("type modifiers must be integers")
                self.advance()
                if self.current.is_op(","):
                    self.advance()
            self.expect_op(")", "to close type modifiers", opener)
        return dtype

    def _case(self, case_token: Token) -> Case:
        operand: Node | None = None
        if not self.current.is_keyword("when"):
            operand = self.expression()
        whens: list[When] = []
        while self.current.is_keyword("when"):
            when_token = self.advance()
            condition = self.expression()
            self.expect_keyword("then", "after 'when' condition")
            result = self.expression()
            whens.append(When(condition, result, pos=when_token.start, end=result.end))
        if not whens:
            raise self.error("case expression needs at least one 'when' branch")
        default: Node | None = None
        if self.current.is_keyword("else"):
            self.advance()
            default = self.expression()
        end_token = self.expect_keyword("end", "to close 'case'")
        return Case(operand, tuple(whens), default, pos=case_token.start, end=end_token.end)

    # -- infix positions -----------------------------------------------------------

    def infix(self, token: Token, left: Node) -> Node:
        if token.kind is TokenKind.KEYWORD:
            return self._keyword_infix(token, left)
        op = token.value
        if op in ("+", "-", "*", "/", "%", "||"):
            right = self.expression(_OPERATOR_BP[op])
            return BinaryOp(op, left, right, pos=left.pos, end=right.end)
        if op in COMPARISON_OPERATORS:
            right = self.expression(BP_COMPARE)
            if self.current.kind is TokenKind.OPERATOR and self.current.value in COMPARISON_OPERATORS:
                raise self.error(
                    "comparison operators cannot be chained",
                    self.current,
                    hint="combine comparisons with 'and', e.g. a < b and b < c, or use 'between'",
                )
            normalised = _NORMALISED_COMPARISON.get(op, op)
            return Comparison(normalised, left, right, pos=left.pos, end=right.end)
        if op in REGEX_OPERATORS:
            pattern = self.expression(BP_PREDICATE)
            return RegexMatch(
                left, pattern, negated=op.startswith("!"), case_insensitive=op.endswith("*"), pos=left.pos, end=pattern.end
            )
        if op == ".":
            return self._member(left)
        if op == "[":
            index = self.expression()
            closer = self.expect_op("]", "to close index", token)
            return Index(left, index, pos=left.pos, end=closer.end)
        if op == "::":
            target = self._type_name()
            return Cast(left, target, pos=left.pos, end=self.tokens[self.index - 1].end)
        raise self.error(f"unexpected {token.describe()}", token)

    def _member(self, left: Node) -> Member:
        token = self.current
        if token.kind not in (TokenKind.IDENTIFIER, TokenKind.KEYWORD, TokenKind.QUOTED_IDENTIFIER):
            raise self.error(f"expected a field name after '.', found {token.describe()}")
        self.advance()
        name = token.text if token.kind is TokenKind.KEYWORD else token.value
        return Member(left, name, pos=left.pos, end=token.end)

    def _keyword_infix(self, token: Token, left: Node) -> Node:
        word = token.value
        if word in ("and", "or"):
            bp = BP_AND if word == "and" else BP_OR
            right = self.expression(bp)
            operands: list[Node] = []
            for side in (left, right):
                # and/or are associative (also under three-valued logic), so chains are flattened.
                if isinstance(side, BoolOp) and side.op == word:
                    operands.extend(side.operands)
                else:
                    operands.append(side)
            return BoolOp(word, tuple(operands), pos=left.pos, end=right.end)
        if word == "is":
            return self._is(token, left)
        negated = False
        if word == "not":
            negated = True
            token = self.advance()
            word = token.value
        builders: dict[str, Callable[[Node, bool], Node]] = {
            "in": self._in,
            "between": self._between,
            "like": lambda node, neg: self._like(node, neg, False),
            "ilike": lambda node, neg: self._like(node, neg, True),
        }
        return builders[word](left, negated)

    def _is(self, token: Token, left: Node) -> Node:
        negated = False
        if self.current.is_keyword("not"):
            self.advance()
            negated = True
        target = self.advance()
        if target.is_keyword("null"):
            return IsNull(left, negated, pos=left.pos, end=target.end)
        if target.is_keyword("true", "false"):
            return IsBool(left, target.value == "true", negated, pos=left.pos, end=target.end)
        if target.is_keyword("distinct"):
            self.expect_keyword("from", "after 'is distinct'")
            right = self.expression(BP_IS)
            return IsDistinct(left, right, negated, pos=left.pos, end=right.end)
        raise self.error(
            f"expected null, true, false or distinct from after 'is', found {target.describe()}",
            target,
            hint="use '=' to compare values",
        )

    def _in(self, left: Node, negated: bool) -> InList:
        opener = self.current
        if not opener.is_op("("):
            raise self.error(f"expected '(' after 'in', found {opener.describe()}", hint="write x in (1, 2, 3)")
        self.advance()
        items = self._comma_list(")", opener, allow_empty=False, allow_trailing=False)
        end = self.tokens[self.index - 1].end
        return InList(left, tuple(items), negated, pos=left.pos, end=end)

    def _between(self, left: Node, negated: bool) -> Between:
        low = self.expression(BP_PREDICATE)
        self.expect_keyword("and", "in 'between ... and ...'")
        high = self.expression(BP_PREDICATE)
        return Between(left, low, high, negated, pos=left.pos, end=high.end)

    def _like(self, left: Node, negated: bool, case_insensitive: bool) -> Like:
        pattern = self.expression(BP_PREDICATE)
        return Like(left, pattern, negated, case_insensitive, pos=left.pos, end=pattern.end)


def parse(source: str) -> Node:
    """Parse ``source`` into an expression tree.

    Raises :class:`~pipewright.core.errors.ExpressionError` with the offending
    position for lexical and syntax errors.
    """
    return Parser(source).parse()


def parse_with_columns(source: str) -> tuple[Node, list[str]]:
    """Parse ``source`` and also return referenced column names in order of appearance."""
    parser = Parser(source)
    node = parser.parse()
    return node, parser.columns
