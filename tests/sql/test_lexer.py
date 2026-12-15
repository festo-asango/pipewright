import pytest

from pipewright.core.errors import QueryError
from pipewright.sql.lexer import TokenType, quote_identifier, tokenize


def kinds(sql):
    return [(t.type, t.value) for t in tokenize(sql)[:-1]]


def test_keywords_are_case_insensitive_and_identifiers_keep_spelling():
    assert kinds("select Amount wHeRe") == [
        (TokenType.KEYWORD, "SELECT"),
        (TokenType.IDENT, "Amount"),
        (TokenType.KEYWORD, "WHERE"),
    ]


def test_quoted_identifiers_and_strings():
    tokens = tokenize('"select" "a ""b""" \'it\'\'s\'')
    assert [(t.type, t.value, t.quoted) for t in tokens[:-1]] == [
        (TokenType.IDENT, "select", True),
        (TokenType.IDENT, 'a "b"', True),
        (TokenType.STRING, "it's", False),
    ]


@pytest.mark.parametrize("text, value", [("42", 42), ("3.5", 3.5), (".5", 0.5), ("1e3", 1000.0)])
def test_numbers(text, value):
    (token,) = tokenize(text)[:-1]
    assert token.type is TokenType.NUMBER
    assert token.value == value and type(token.value) is type(value)


def test_operators_parameters_and_comments():
    sql = "a <= :limit -- comment\n AND b <> ? /* block */ || x::int"
    assert kinds(sql) == [
        (TokenType.IDENT, "a"),
        (TokenType.OP, "<="),
        (TokenType.PARAM, "limit"),
        (TokenType.KEYWORD, "AND"),
        (TokenType.IDENT, "b"),
        (TokenType.OP, "<>"),
        (TokenType.PARAM, None),
        (TokenType.OP, "||"),
        (TokenType.IDENT, "x"),
        (TokenType.OP, "::"),
        (TokenType.IDENT, "int"),
    ]


def test_positions_and_eof():
    tokens = tokenize("SELECT  name")
    assert [(t.pos, t.end) for t in tokens] == [(0, 6), (8, 12), (12, 12)]
    assert tokens[-1].type is TokenType.EOF


@pytest.mark.parametrize(
    "sql, message, position",
    [
        ("SELECT 'abc", "unterminated string literal", 7),
        ("SELECT /* x", "unterminated block comment", 7),
        ("SELECT 12abc", "invalid number", 7),
        ("SELECT a # b", "unexpected character '#'", 9),
    ],
)
def test_errors_carry_position(sql, message, position):
    with pytest.raises(QueryError) as info:
        tokenize(sql)
    assert message in info.value.message
    assert info.value.position == position


def test_quote_identifier():
    assert quote_identifier("amount") == "amount"
    assert quote_identifier("Amount") == '"Amount"'
    assert quote_identifier("order") == '"order"'
