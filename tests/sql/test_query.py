import pytest

from pipewright.core.errors import QueryError
from pipewright.core.table import Table
from pipewright.sql.database import Database


@pytest.fixture
def db():
    customers = Table.from_rows([
        {"id": 1, "name": "Ada", "city": "London"},
        {"id": 2, "name": "Grace", "city": "Paris"},
        {"id": 3, "name": "Linus", "city": None},
    ])
    orders = Table.from_rows([
        {"oid": 10, "customer_id": 1, "amount": 30.0},
        {"oid": 11, "customer_id": 1, "amount": 12.5},
        {"oid": 12, "customer_id": 2, "amount": 99.0},
    ])
    # The optimizer is exercised separately; these tests check query semantics.
    return Database({"customers": customers, "orders": orders}, optimize=False)


def test_select_where_order_by(db):
    result = db.query("SELECT id, name AS who FROM customers WHERE city = 'London' OR id > 2 ORDER BY id DESC")
    assert result.columns == ["id", "who"]
    assert result.to_records() == [(3, "Linus"), (1, "Ada")]


def test_null_comparison_filters_rows_out(db):
    assert db.query("SELECT id FROM customers WHERE city <> 'London'").to_records() == [(2,)]


def test_left_join(db):
    result = db.query(
        "SELECT c.name, o.oid FROM customers c LEFT JOIN orders o ON o.customer_id = c.id ORDER BY o.oid"
    )
    assert result.to_records() == [("Ada", 10), ("Ada", 11), ("Grace", 12), ("Linus", None)]


def test_join_group_by(db):
    result = db.query(
        "SELECT c.name, count(*) AS n, sum(o.amount) AS total FROM customers c JOIN orders o "
        "ON o.customer_id = c.id WHERE o.amount > 20 GROUP BY c.name ORDER BY total DESC"
    )
    assert result.to_records() == [("Grace", 1, 99.0), ("Ada", 1, 30.0)]


def test_ungrouped_column_is_rejected(db):
    with pytest.raises(QueryError, match="must appear in the GROUP BY clause"):
        db.query("SELECT name, count(*) FROM customers GROUP BY city")
