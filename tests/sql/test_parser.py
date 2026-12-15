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


def expr_of(text):
    return select_of(f"SELECT {text}").items[0].expr


def test_select_clauses():
    statement = parse(
        "SELECT DISTINCT *, a AS x, count(*) FROM t WHERE b > 1 GROUP BY a HAVING count(*) > 3 "
        "ORDER BY a DESC NULLS FIRST LIMIT 10 OFFSET 5"
    )
    select = statement.body
    assert select.distinct
    assert select.items[0].expr == Star()
    assert select.items[1].alias == "x"
    assert select.items[2].expr == FunctionCall("count", star=True)
    assert select.from_ == TableRef("t")
    assert select.where == BinaryOp(">", ColumnRef(("b",)), Literal(1, DataType.INT))
    assert select.group_by == (ColumnRef(("a",)),)
    (key,) = statement.order_by
    assert key.descending and key.nulls_first is True
    assert statement.limit == Literal(10, DataType.INT)


@pytest.mark.parametrize("text, kind", [("JOIN", "inner"), ("LEFT OUTER JOIN", "left"), ("FULL JOIN", "full")])
def test_join_kinds(text, kind):
    join = select_of(f"SELECT * FROM a {text} b ON a.id = b.id").from_
    assert join.kind == kind
    assert join.condition == BinaryOp("=", ColumnRef(("a", "id")), ColumnRef(("b", "id")))


def test_operator_precedence():
    assert expr_of("1 + 2 * 3") == BinaryOp(
        "+", Literal(1, DataType.INT), BinaryOp("*", Literal(2, DataType.INT), Literal(3, DataType.INT))
    )
    logical = expr_of("a OR b AND NOT c IS NULL")
    assert logical.op == "OR" and logical.right.op == "AND"
    assert logical.right.right == UnaryOp("NOT", IsNull(ColumnRef(("c",))))
    assert isinstance(expr_of("x NOT IN (1, 2)"), InList)


def test_set_operation_precedence():
    body = parse("SELECT 1 UNION SELECT 2 INTERSECT SELECT 3").body
    assert isinstance(body, SetOperation) and body.op == "union"
    assert body.right.op == "intersect"


def test_dml_statements():
    insert = parse("INSERT INTO t (a, b) VALUES (1, 2), (3, 4)")
    assert isinstance(insert, Insert) and insert.columns == ("a", "b")
    update = parse("UPDATE t SET a = a + 1 WHERE id = 3")
    assert isinstance(update, Update) and update.assignments[0][0] == "a"
    assert isinstance(parse("DELETE FROM t WHERE id = 3"), Delete)


@pytest.mark.parametrize(
    "sql, message",
    [
        ("SELECT", "expected an expression"),
        ("SELECT a FROM", "expected a table name"),
        ("SELECT * FROM a JOIN b", "expected ON or USING"),
        ("SELECT 1; SELECT 2", "expected a single statement"),
    ],
)
def test_syntax_errors(sql, message):
    with pytest.raises(QueryError) as info:
        parse(sql)
    assert message in info.value.message
