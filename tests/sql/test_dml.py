import pytest

from pipewright.core.errors import QueryError
from pipewright.core.types import DataType
from pipewright.sql.database import Database


@pytest.fixture
def db():
    database = Database(optimize=False)
    database.execute("CREATE TABLE items (id INT NOT NULL, name TEXT, price FLOAT)")
    return database


def test_create_insert_update_delete(db):
    assert db.table("items").schema.field("id").dtype is DataType.INT
    assert db.execute("INSERT INTO items VALUES (1, 'bolt', 0.5), (2, 'nut', 0.25), (3, 'gear', 4)") == 3
    assert db.execute("UPDATE items SET price = price * 2 WHERE price < 1") == 2
    assert db.execute("DELETE FROM items WHERE name = 'nut'") == 1
    assert db.query("SELECT id, price FROM items ORDER BY id").to_records() == [(1, 1.0), (3, 4.0)]


def test_not_null_column_rejects_null(db):
    with pytest.raises(QueryError, match="NOT NULL"):
        db.execute("INSERT INTO items (name) VALUES ('x')")
    assert db.table("items").num_rows == 0
