import pytest

from pipewright.core import ColumnNotFoundError, DataType, Table, TransformError
from pipewright.transforms.aggregate import Aggregate


def requests() -> Table:
    return Table.from_rows(
        [
            {"region": "eu", "status": "ok", "latency": 120, "user": "a"},
            {"region": "eu", "status": "err", "latency": 300, "user": "b"},
            {"region": "us", "status": "ok", "latency": 80, "user": "a"},
            {"region": "eu", "status": "ok", "latency": None, "user": "a"},
            {"region": "us", "status": "ok", "latency": 100, "user": "c"},
        ]
    )


def test_group_by_with_named_outputs():
    result = Aggregate(
        {"n": "count(*)", "measured": "count(latency)", "total": "sum(latency)", "p50": "percentile(latency, 0.5)"},
        by="region",
    ).apply(requests())
    assert result.columns == ["region", "n", "measured", "total", "p50"]
    assert result.rows == [
        {"region": "eu", "n": 3, "measured": 2, "total": 420, "p50": 210.0},
        {"region": "us", "n": 2, "measured": 2, "total": 180, "p50": 90.0},
    ]
    assert result.schema.field("total").dtype is DataType.INT
    assert result.schema.field("p50").dtype is DataType.FLOAT


def test_distinct_filtered_and_expression_aggregates():
    result = Aggregate(
        {
            "users": "count(distinct user)",
            "errors": "count(*) filter (where status = 'err')",
            "slow_ms": "sum(latency - 100) filter (where latency > 100)",
        },
        by=["region"],
    ).apply(requests())
    assert result.column("users") == [2, 2]
    assert result.column("errors") == [1, 0]
    assert result.column("slow_ms") == [220, None]


def test_whole_table_aggregate_and_empty_input():
    total = Aggregate({"n": "count(*)", "worst": "max(latency)"}).apply(requests())
    assert total.rows == [{"n": 5, "worst": 300}]
    empty = Aggregate({"n": "count(*)", "worst": "max(latency)"}).apply(requests().head(0))
    assert empty.rows == [{"n": 0, "worst": None}]


def test_output_schema_and_validation():
    agg = Aggregate({"total": "sum(latency)", "n": "count(*)"}, by="region")
    schema = agg.output_schema(requests().schema)
    assert schema.names == ["region", "total", "n"]
    assert schema.field("n").dtype is DataType.INT
    with pytest.raises(ColumnNotFoundError):
        Aggregate({"t": "sum(duration)"}).apply(requests())
    with pytest.raises(TransformError, match="duplicate"):
        Aggregate({"region": "count(*)"}, by="region")
    with pytest.raises(TransformError, match="rollup"):
        Aggregate({"n": "count(*)"}, grouping_column="g")
