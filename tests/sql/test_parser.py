import pytest

from pipewright.core.errors import QueryError
from pipewright.core.types import DataType
from pipewright.sql.ast import BinaryOp, ColumnRef, FunctionCall, InList, IsNull, Literal, Star, UnaryOp
from pipewright.sql.parser import parse
from pipewright.sql.statements import Delete, Insert, Query, Select, SetOperation, TableRef, Update


def select_of(sql):
    statement = parse(sql)
    assert isinstance(statement, Query) and isinstance(statement.body, Select)
    return statement.body
