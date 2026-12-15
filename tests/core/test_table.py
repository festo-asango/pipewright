import pytest

from pipewright.core.errors import ColumnNotFoundError, SchemaError
from pipewright.core.schema import Schema
from pipewright.core.table import Table
from pipewright.core.types import DataType


@pytest.fixture
def people():
    return Table.from_rows(
        [
            {"id": 1, "name": "ada", "team": "red", "score": 9.5},
            {"id": 2, "name": "bo", "team": "blue", "score": None},
            {"id": 3, "name": "cy", "team": "red", "score": 7.0},
            {"id": 4, "name": "di", "team": "blue", "score": 8.25},
        ]
    )


def test_inferred_schema(people):
    assert people.schema.types == [DataType.INT, DataType.STRING, DataType.STRING, DataType.FLOAT]
    assert people.shape == (4, 4)
    assert len(people) == 4 and bool(people)


def test_rows_are_normalised_to_schema_order():
    table = Table(Schema.of(a="int", b="int"), [{"b": 2, "a": 1, "extra": 3}, {"a": 5}])
    assert table.rows == [{"a": 1, "b": 2}, {"a": 5, "b": None}]


def test_constructors_agree():
    from_columns = Table.from_columns({"a": [1, 2], "b": ["x", "y"]})
    from_records = Table.from_records(["a", "b"], [(1, "x"), (2, "y")])
    assert from_columns == from_records
    with pytest.raises(SchemaError):
        Table.from_columns({"a": [1], "b": []})


def test_from_rows_coerce():
    table = Table.from_rows([{"n": "1"}], Schema.of(n="int"), coerce=True)
    assert table.column("n") == [1]


def test_indexing(people):
    assert people[0]["name"] == "ada"
    assert people["id"] == [1, 2, 3, 4]
    assert people[1:3].column("id") == [2, 3]
    with pytest.raises(ColumnNotFoundError):
        people.column("age")


def test_head_tail_take(people):
    assert people.head(2).column("id") == [1, 2]
    assert people.tail(1).column("id") == [4]
    assert people.tail(0).num_rows == 0
    assert people.take([3, 0]).column("id") == [4, 1]


def test_batches(people):
    sizes = [len(b) for b in people.batches(3)]
    assert sizes == [3, 1]
    with pytest.raises(ValueError):
        list(people.batches(0))


def test_select_drop_rename(people):
    assert people.select(["name", "id"]).columns == ["name", "id"]
    assert people.drop(["team"]).columns == ["id", "name", "score"]
    renamed = people.rename({"name": "who"})
    assert renamed.columns == ["id", "who", "team", "score"]
    assert renamed.column("who")[0] == "ada"


def test_with_column_sequence_and_callable(people):
    added = people.with_column("double", lambda r: r["id"] * 2)
    assert added.column("double") == [2, 4, 6, 8]
    assert added.schema.dtype_of("double") is DataType.INT
    replaced = people.with_column("id", ["a", "b", "c", "d"])
    assert replaced.columns == people.columns
    assert replaced.schema.dtype_of("id") is DataType.STRING
    with pytest.raises(SchemaError):
        people.with_column("bad", [1])
