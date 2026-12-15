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


def test_filter_drop_mode_and_null_conditions():
    table = sales()
    assert Filter("qty > 2", mode="drop").apply(table).column("id") == [2, 3]
    assert Filter("qty > 2").apply(table).column("id") == [1, 4]
    assert Filter("qty > 2", null_as=True).apply(table).column("id") == [1, 2, 4]


def test_filter_accepts_callables():
    assert Filter(lambda row: row["id"] % 2 == 0).apply(sales()).column("id") == [2, 4]


def test_filter_unknown_column_and_bad_mode():
    with pytest.raises(ColumnNotFoundError):
        Filter("amount > 1").apply(sales())
    with pytest.raises(TransformError, match="mode"):
        Filter("qty > 1", mode="maybe")


def test_filter_from_options_requires_where():
    with pytest.raises(Exception, match="where"):
        Filter.from_options({})


def test_derive_evaluates_in_order():
    derive = Derive({"revenue": "qty * price", "big": "revenue >= 30", "tag": {"value": "x"}})
    result = derive.apply(sales())
    assert result.columns[-3:] == ["revenue", "big", "tag"]
    assert result.column("revenue") == [30.0, None, 25.0, 17.5]
    assert result.column("big") == [True, None, False, False]
    assert result.schema.field("revenue").dtype is DataType.FLOAT
    assert result.column("tag") == ["x"] * 4


def test_derive_overwrites_in_place_and_supports_callables():
    result = Derive({"price": lambda row: row["price"] * 2}).apply(sales())
    assert result.columns == ["id", "region", "qty", "price"]
    assert result.column("price") == [20.0, 8.0, 50.0, 5.0]


def test_derive_declared_types_coerce_values():
    result = Derive({"code": {"expr": "id * 10", "type": "string"}}).apply(sales())
    assert result.column("code") == ["10", "20", "30", "40"]
    assert result.schema.field("code").dtype is DataType.STRING
    with pytest.raises(TransformError, match="derived column 'region'"):
        Derive({"region": "region"}, types={"region": "int"}).apply(sales())
    nulls = Derive({"region": "region"}, types={"region": "int"}, on_error="null").apply(sales())
    assert nulls.column("region") == [None] * 4


def test_derive_output_schema_and_overwrite_guard():
    schema = Derive({"total": "qty * price", "flag": {"value": True}}).output_schema(sales().schema)
    assert schema.names[-2:] == ["total", "flag"]
    assert schema.field("flag").dtype is DataType.BOOL
    with pytest.raises(TransformError, match="overwrite"):
        Derive({"qty": "qty + 1"}, overwrite=False).apply(sales())
    with pytest.raises(ColumnNotFoundError):
        Derive({"x": "missing + 1"}).output_schema(sales().schema)
