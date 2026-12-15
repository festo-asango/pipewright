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
