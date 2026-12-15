import pytest

from pipewright.core import ColumnNotFoundError, Table, TransformError
from pipewright.transforms.join import Join, join_tables


def orders() -> Table:
    return Table.from_rows(
        [
            {"order_id": 1, "customer_id": 10, "total": 5.0},
            {"order_id": 2, "customer_id": 20, "total": 7.5},
            {"order_id": 3, "customer_id": 10, "total": 1.0},
            {"order_id": 4, "customer_id": None, "total": 2.0},
            {"order_id": 5, "customer_id": 40, "total": 3.0},
        ]
    )


def customers() -> Table:
    return Table.from_rows(
        [
            {"customer_id": 10, "name": "Ada", "total": 100},
            {"customer_id": 20, "name": "Alan", "total": 50},
            {"customer_id": 30, "name": "Grace", "total": 0},
        ]
    )


def pairs(table: Table, *columns: str) -> list[tuple]:
    return [tuple(row[c] for c in columns) for row in table.rows]
