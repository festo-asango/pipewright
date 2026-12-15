import pytest

from pipewright.core.errors import ExpressionError
from pipewright.expr.nodes import (
    Between,
    BinaryOp,
    BoolOp,
    Call,
    Case,
    Column,
    Comparison,
    InList,
    IsNull,
    Literal,
    Not,
    Unary,
)
from pipewright.expr.parser import parse

x, y, z = Column("x"), Column("y"), Column("z")


class TestPrecedence:
    def test_multiplication_binds_tighter_than_addition(self):
        assert parse("x + y * 2") == BinaryOp("+", x, BinaryOp("*", y, Literal(2)))

    def test_left_associativity(self):
        assert parse("x - y - z") == BinaryOp("-", BinaryOp("-", x, y), z)

    def test_parentheses_override(self):
        assert parse("(x + y) * 2") == BinaryOp("*", BinaryOp("+", x, y), Literal(2))

    def test_unary_minus(self):
        assert parse("-x * y") == BinaryOp("*", Unary("-", x), y)

    def test_logical_operators(self):
        tree = parse("not x = 1 and y or z")
        assert tree == BoolOp("or", (BoolOp("and", (Not(Comparison("=", x, Literal(1))), y)), z))

    def test_equality_spellings_are_normalised(self):
        assert parse("x == 1") == parse("x = 1")



class TestPredicates:
    def test_in_and_not_in(self):
        assert parse("x in (1, 2)") == InList(x, (Literal(1), Literal(2)))
        assert parse("x not in ('a')") == InList(x, (Literal("a"),), negated=True)

    def test_between_does_not_swallow_following_and(self):
        assert parse("x between 1 and 5 and y") == BoolOp("and", (Between(x, Literal(1), Literal(5)), y))

    def test_is_null(self):
        assert parse("x IS NOT NULL") == IsNull(x, negated=True)


class TestOperands:
    def test_literals(self):
        assert parse("true") == Literal(True)
        assert parse("NULL") == Literal(None)

    def test_calls(self):
        assert parse("COALESCE(x, 0)") == Call("coalesce", (x, Literal(0)))

    def test_case(self):
        tree = parse("case when x > 1 then 'big' else 'small' end")
        assert isinstance(tree, Case)
        assert tree.operand is None and len(tree.whens) == 1
        assert tree.default == Literal("small")


@pytest.mark.parametrize(
    "source, message, position",
    [
        ("x +", "unexpected end of expression", 3),
        ("(x + 1", "expected ')'", 6),
    ],
)
def test_syntax_errors(source, message, position):
    with pytest.raises(ExpressionError) as info:
        parse(source)
    assert message in info.value.message
    assert info.value.position == position


def test_nodes_record_source_spans():
    tree = parse("a + upper(b)")
    assert (tree.pos, tree.end) == (0, 12)
    assert (tree.right.pos, tree.right.end) == (4, 12)
