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


def test_inner_join_suffixes_clashing_columns():
    result = join_tables(orders(), customers(), on="customer_id")
    assert result.columns == ["order_id", "customer_id", "total", "name", "total_right"]
    assert pairs(result, "order_id", "name", "total_right") == [(1, "Ada", 100), (2, "Alan", 50), (3, "Ada", 100)]


def test_left_join_keeps_unmatched_and_null_keys():
    result = join_tables(orders(), customers(), on="customer_id", how="left")
    assert pairs(result, "order_id", "name") == [(1, "Ada"), (2, "Alan"), (3, "Ada"), (4, None), (5, None)]
    assert result.schema.field("name").nullable


def test_right_join_follows_right_order_and_coalesces_keys():
    result = join_tables(orders(), customers(), on="customer_id", how="right")
    assert pairs(result, "order_id", "customer_id") == [(1, 10), (3, 10), (2, 20), (None, 30)]


def test_full_join_with_indicator():
    result = join_tables(orders(), customers(), on="customer_id", how="outer", indicator="side")
    assert pairs(result, "customer_id", "side")[-3:] == [(None, "left_only"), (40, "left_only"), (30, "right_only")]
    assert result.num_rows == 6


def test_semi_and_anti_joins_return_left_columns_only():
    semi = join_tables(orders(), customers(), on="customer_id", how="semi")
    anti = join_tables(orders(), customers(), on="customer_id", how="anti")
    assert semi.columns == orders().columns
    assert semi.column("order_id") == [1, 2, 3]
    assert anti.column("order_id") == [4, 5]


def test_left_on_right_on_and_right_column_selection():
    renamed = customers().rename({"customer_id": "id"})
    result = join_tables(orders(), renamed, left_on="customer_id", right_on="id", how="left", right_columns=["name"])
    assert result.columns == ["order_id", "customer_id", "total", "name"]
    both = join_tables(orders(), renamed, left_on="customer_id", right_on="id")
    assert both.columns == ["order_id", "customer_id", "total", "id", "name", "total_right"]


def test_cardinality_validation():
    with pytest.raises(TransformError, match="duplicate key"):
        join_tables(orders(), customers(), on="customer_id", validate="one_to_one")
    assert join_tables(orders(), customers(), on="customer_id", validate="m:1").num_rows == 3
    with pytest.raises(TransformError, match="right side"):
        join_tables(customers(), orders(), on="customer_id", validate="one_to_one")


def test_join_configuration_errors():
    with pytest.raises(TransformError, match="either 'on'"):
        Join(on="a", left_on="a", right_on="b")
    with pytest.raises(TransformError, match="same number"):
        Join(left_on=["a", "b"], right_on="a")
    with pytest.raises(TransformError, match="how"):
        Join(on="a", how="sideways")
    with pytest.raises(TransformError, match="missing input"):
        Join(on="customer_id").apply_many({"left": orders()})
    with pytest.raises(ColumnNotFoundError):
        join_tables(orders(), customers(), on="nope")
    with pytest.raises(Exception, match="requires inputs"):
        Join(on="customer_id").apply(orders())
