import pytest

from pipewright.core import ColumnNotFoundError, DataType, RunContext, Table, TransformError
from pipewright.transforms.derive import Derive
from pipewright.transforms.filtering import Filter


def sales() -> Table:
    return Table.from_rows(
        [
            {"id": 1, "region": "eu", "qty": 3, "price": 10.0},
            {"id": 2, "region": "us", "qty": None, "price": 4.0},
            {"id": 3, "region": "eu", "qty": 1, "price": 25.0},
            {"id": 4, "region": "apac", "qty": 7, "price": 2.5},
        ]
    )


def test_filter_keeps_matching_rows_and_records_metrics():
    ctx = RunContext()
    result = Filter("region = 'eu' and price > 5").apply(sales(), ctx)
    assert result.column("id") == [1, 3]
    assert result.schema == sales().schema
    assert ctx.metrics.counters["transform.filter.rows_removed"] == 2
