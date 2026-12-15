import datetime
import decimal
import sqlite3

import pytest

from pipewright.core import DataType
from pipewright.io.sqlite_source import SqliteSource


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "shop.db"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE orders (id INTEGER PRIMARY KEY, customer VARCHAR(40) NOT NULL, placed DATE, total DECIMAL TEXT, paid BOOLEAN);
            INSERT INTO orders VALUES (1, 'ann', '2024-01-31', '10.50', 1);
            INSERT INTO orders VALUES (2, 'bob', NULL, '3.00', 0);
            INSERT INTO orders VALUES (3, 'ann', '2024-02-02', NULL, 1);
            """
        )
    connection.close()
    return path


def test_table_read_maps_declared_types(database):
    table = SqliteSource(database, table="orders").read()
    assert table.schema.types == [DataType.INT, DataType.STRING, DataType.DATE, DataType.DECIMAL, DataType.BOOL]
    assert table.rows[0] == {"id": 1, "customer": "ann", "placed": datetime.date(2024, 1, 31), "total": decimal.Decimal("10.50"), "paid": True}

