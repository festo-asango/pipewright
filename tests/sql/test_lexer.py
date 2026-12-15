import pytest

from pipewright.core.errors import QueryError
from pipewright.sql.lexer import TokenType, quote_identifier, tokenize


def kinds(sql):
    return [(t.type, t.value) for t in tokenize(sql)[:-1]]
