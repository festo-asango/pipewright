import datetime as dt
import decimal

import pytest

from pipewright.core import DataType, RunContext, Table, TransformError
from pipewright.transforms.cast import Cast


def raw() -> Table:
    return Table.from_rows(
        [
            {"qty": "3", "price": "9.99", "day": "2024-02-01", "flag": "yes"},
            {"qty": "x", "price": "1,250.00", "day": "01/03/2024", "flag": "no"},
            {"qty": None, "price": "", "day": None, "flag": "0"},
        ]
    )


def test_cast_converts_values_and_schema():
    result = Cast({"price": "decimal", "flag": "bool"}).apply(raw())
    assert result.column("price") == [decimal.Decimal("9.99"), decimal.Decimal("1250.00"), None]
    assert result.column("flag") == [True, False, False]
    assert result.schema.field("price").dtype is DataType.DECIMAL
    assert result.schema.field("qty").dtype is DataType.STRING


def test_cast_raise_policy_reports_column_and_row():
    with pytest.raises(TransformError, match="column 'qty' on row 1"):
        Cast({"qty": "int"}).apply(raw())


def test_cast_null_policy_with_error_column_and_metrics():
    ctx = RunContext()
    result = Cast({"qty": "int"}, on_error="null", error_column="cast_errors").apply(raw(), ctx)
    assert result.column("qty") == [3, None, None]
    assert result.column("cast_errors") == [[], ["qty"], []]
    assert ctx.metrics.counters["transform.cast.failures"] == 1


def test_cast_keep_policy_marks_column_untyped():
    result = Cast({"qty": "int"}, on_error="keep").apply(raw())
    assert result.column("qty") == [3, "x", None]
    assert result.schema.field("qty").dtype is DataType.ANY
