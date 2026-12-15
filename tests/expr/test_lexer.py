import pytest

from pipewright.core.errors import ExpressionError
from pipewright.expr.lexer import tokenize
from pipewright.expr.tokens import TokenKind


@pytest.mark.parametrize(
    "source, kind, value",
    [
        ("42", TokenKind.INTEGER, 42),
        ("3.25", TokenKind.FLOAT, 3.25),
        ("2.5e-3", TokenKind.FLOAT, 0.0025),
    ],
)
def test_number_literals(source, kind, value):
    token = tokenize(source)[0]
    assert (token.kind, token.value, token.text) == (kind, value, source)


@pytest.mark.parametrize(
    "source, value",
    [
        ("'plain'", "plain"),
        ('"double"', "double"),
        ("'it''s'", "it's"),
    ],
)
def test_string_literals(source, value):
    token = tokenize(source)[0]
    assert token.kind is TokenKind.STRING
    assert token.value == value


def test_keywords_are_case_insensitive():
    tokens = tokenize("x AND y Or NOT z")[:-1]
    assert [(t.kind, t.value) for t in tokens] == [
        (TokenKind.IDENTIFIER, "x"),
        (TokenKind.KEYWORD, "and"),
        (TokenKind.IDENTIFIER, "y"),
        (TokenKind.KEYWORD, "or"),
        (TokenKind.KEYWORD, "not"),
        (TokenKind.IDENTIFIER, "z"),
    ]


def test_operators_match_longest_first():
    tokens = tokenize("a<=b<>c||d == e != f")[:-1]
    assert [t.value for t in tokens if t.kind is TokenKind.OPERATOR] == ["<=", "<>", "||", "==", "!="]


def test_token_positions_and_eof():
    tokens = tokenize("  price * 2 ")
    assert [(t.start, t.end) for t in tokens] == [(2, 7), (8, 9), (10, 11), (12, 12)]
    assert tokens[-1].kind is TokenKind.EOF


def test_unexpected_character_reports_position():
    with pytest.raises(ExpressionError, match="unexpected character '#'") as info:
        tokenize("price # 2")
    assert info.value.position == 6
    assert info.value.pointer() == "price # 2\n      ^"
