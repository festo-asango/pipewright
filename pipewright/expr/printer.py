"""Render expression trees back to source text.

:func:`to_source` produces text that parses back to an equal tree
(``parse(to_source(tree)) == tree``) while inserting only the parentheses
that operator precedence requires.  :func:`dump` renders an indented
structural view that is handy when debugging the parser or optimizer.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import math
from typing import Any

from ..core.errors import ExpressionError
from .literals import literal_prefix, temporal_text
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
    NodeVisitor,
    Not,
    Parameter,
    RegexMatch,
    Unary,
    When,
)
from .tokens import KEYWORDS

ATOM = 120
POSTFIX = 110
UNARY = 100
_BINARY_PRECEDENCE = {"||": 70, "+": 80, "-": 80, "*": 90, "/": 90, "%": 90}
_PREDICATE = 60
_COMPARE = 50
_IS = 40
_NOT = 30
_BOOL_PRECEDENCE = {"and": 20, "or": 10}
_DUMP_ATTRIBUTES = ("op", "name", "negated", "case_insensitive", "safe")
_ESCAPES = {"\\": "\\\\", "'": "\\'", "\n": "\\n", "\t": "\\t", "\r": "\\r", "\0": "\\0"}


def precedence(node: Node) -> int:
    """Binding strength of the operator at the root of ``node``."""
    if isinstance(node, BoolOp):
        return _BOOL_PRECEDENCE[node.op]
    if isinstance(node, Not):
        return _NOT
    if isinstance(node, (IsNull, IsBool, IsDistinct)):
        return _IS
    if isinstance(node, Comparison):
        return _COMPARE
    if isinstance(node, (InList, Between, Like, RegexMatch)):
        return _PREDICATE
    if isinstance(node, BinaryOp):
        return _BINARY_PRECEDENCE[node.op]
    if isinstance(node, Unary):
        return UNARY
    if isinstance(node, Literal) and _is_negative_number(node.value):
        return UNARY
    if isinstance(node, (Member, Index)):
        return POSTFIX
    return ATOM


def _is_negative_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float, decimal.Decimal)):
        return False
    return value < 0 or (isinstance(value, float) and math.copysign(1.0, value) < 0 and value == 0)


def quote_string(text: str) -> str:
    """Single-quote ``text`` using escapes the lexer understands."""
    out = []
    for ch in text:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    return "'" + "".join(out) + "'"


def quote_identifier(name: str) -> str:
    """Return ``name`` bare if it lexes as a plain identifier, else back-ticked."""
    if name.isidentifier() and name.lower() not in KEYWORDS:
        return name
    return "`" + name.replace("`", "``") + "`"


def format_literal(value: Any) -> str:
    """Source text for a constant value.

    Raises :class:`ExpressionError` for values without a literal syntax
    (maps and arbitrary objects).
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value):
            return repr(value)
        return f"cast({quote_string(repr(value))} as float)"
    if isinstance(value, decimal.Decimal):
        return f"cast({quote_string(str(value))} as decimal)"
    if isinstance(value, str):
        return quote_string(value)
    if isinstance(value, (_dt.date, _dt.time, _dt.timedelta)):
        return f"{literal_prefix(value)} {quote_string(temporal_text(value))}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(format_literal(item) for item in value) + "]"
    if isinstance(value, (bytes, bytearray)):
        return f"cast({quote_string('0x' + bytes(value).hex())} as bytes)"
    raise ExpressionError(f"cannot render a {type(value).__name__} value as an expression literal")


class SourcePrinter(NodeVisitor[str]):
    """Visitor implementing :func:`to_source`."""

    def child(self, node: Node, minimum: int) -> str:
        text = self.visit(node)
        if precedence(node) < minimum:
            return f"({text})"
        return text

    def visit_Literal(self, node: Literal) -> str:
        return format_literal(node.value)

    def visit_Column(self, node: Column) -> str:
        return quote_identifier(node.name)

    def visit_Parameter(self, node: Parameter) -> str:
        return "$" + node.name

    def visit_Unary(self, node: Unary) -> str:
        operand = self.child(node.operand, UNARY)
        separator = " " if operand.startswith(("-", "+")) else ""
        return f"{node.op}{separator}{operand}"

    def visit_Not(self, node: Not) -> str:
        return "not " + self.child(node.operand, _NOT)

    def visit_BinaryOp(self, node: BinaryOp) -> str:
        prec = _BINARY_PRECEDENCE[node.op]
        return f"{self.child(node.left, prec)} {node.op} {self.child(node.right, prec + 1)}"

    def visit_Comparison(self, node: Comparison) -> str:
        return f"{self.child(node.left, _COMPARE + 1)} {node.op} {self.child(node.right, _COMPARE + 1)}"

    def visit_BoolOp(self, node: BoolOp) -> str:
        prec = _BOOL_PRECEDENCE[node.op]
        return f" {node.op} ".join(self.child(operand, prec + 1) for operand in node.operands)

    def visit_IsNull(self, node: IsNull) -> str:
        return f"{self.child(node.operand, _IS + 1)} is {'not ' if node.negated else ''}null"

    def visit_IsBool(self, node: IsBool) -> str:
        value = "true" if node.value else "false"
        return f"{self.child(node.operand, _IS + 1)} is {'not ' if node.negated else ''}{value}"

    def visit_IsDistinct(self, node: IsDistinct) -> str:
        middle = "is not distinct from" if node.negated else "is distinct from"
        return f"{self.child(node.left, _IS + 1)} {middle} {self.child(node.right, _IS + 1)}"

    def visit_InList(self, node: InList) -> str:
        items = ", ".join(self.visit(item) for item in node.items)
        keyword = "not in" if node.negated else "in"
        return f"{self.child(node.operand, _PREDICATE)} {keyword} ({items})"

    def visit_Between(self, node: Between) -> str:
        keyword = "not between" if node.negated else "between"
        low = self.child(node.low, _PREDICATE + 1)
        high = self.child(node.high, _PREDICATE + 1)
        return f"{self.child(node.operand, _PREDICATE)} {keyword} {low} and {high}"

    def visit_Like(self, node: Like) -> str:
        keyword = ("not " if node.negated else "") + ("ilike" if node.case_insensitive else "like")
        return f"{self.child(node.operand, _PREDICATE)} {keyword} {self.child(node.pattern, _PREDICATE + 1)}"

    def visit_RegexMatch(self, node: RegexMatch) -> str:
        op = ("!" if node.negated else "") + "~" + ("*" if node.case_insensitive else "")
        return f"{self.child(node.operand, _PREDICATE)} {op} {self.child(node.pattern, _PREDICATE + 1)}"

    def visit_Member(self, node: Member) -> str:
        return f"{self.child(node.operand, POSTFIX)}.{quote_identifier(node.name)}"

    def visit_Index(self, node: Index) -> str:
        return f"{self.child(node.operand, POSTFIX)}[{self.visit(node.index)}]"

    def visit_Call(self, node: Call) -> str:
        return f"{node.name}({', '.join(self.visit(arg) for arg in node.args)})"

    def visit_ListExpr(self, node: ListExpr) -> str:
        return "[" + ", ".join(self.visit(item) for item in node.items) + "]"

    def visit_When(self, node: When) -> str:
        return f"when {self.visit(node.condition)} then {self.visit(node.result)}"

    def visit_Case(self, node: Case) -> str:
        parts = ["case"]
        if node.operand is not None:
            parts.append(self.visit(node.operand))
        parts.extend(self.visit(when) for when in node.whens)
        if node.default is not None:
            parts.append("else " + self.visit(node.default))
        parts.append("end")
        return " ".join(parts)

    def visit_Cast(self, node: Cast) -> str:
        name = "try_cast" if node.safe else "cast"
        return f"{name}({self.visit(node.operand)} as {node.target.value})"

    def generic_visit(self, node: Node, *args: Any, **kwargs: Any) -> str:
        raise ExpressionError(f"cannot render node of type {type(node).__name__}")


_PRINTER = SourcePrinter()


def to_source(node: Node) -> str:
    """Render ``node`` as expression source with minimal parentheses."""
    return _PRINTER.visit(node)


def dump(node: Node, indent: str = "  ") -> str:
    """Multi-line structural rendering of a tree, one node per line."""
    lines: list[str] = []

    def describe(current: Node) -> str:
        if isinstance(current, Literal):
            try:
                return f"Literal {format_literal(current.value)}"
            except ExpressionError:
                return f"Literal {current.value!r}"
        if isinstance(current, Column):
            return f"Column {quote_identifier(current.name)}"
        attributes = []
        for attr in _DUMP_ATTRIBUTES:
            value = getattr(current, attr, None)
            if value is not None and value is not False:
                attributes.append(f"{attr}={value}")
        if isinstance(current, IsBool):
            attributes.append(f"value={'true' if current.value else 'false'}")
        if isinstance(current, Cast):
            attributes.append(f"target={current.target.value}")
        suffix = (" " + " ".join(attributes)) if attributes else ""
        return type(current).__name__ + suffix

    def visit(current: Node, level: int) -> None:
        lines.append(indent * level + describe(current))
        for child in current.children():
            visit(child, level + 1)

    visit(node, 0)
    return "\n".join(lines)
