import pytest

from pipewright.core import ColumnNotFoundError, Table, TransformError
from pipewright.transforms.projection import Drop, Rename, Select


def people() -> Table:
    return Table.from_rows(
        [
            {"id": 1, "firstName": "Ada", "lastName": "Lovelace", "score_math": 9, "score_art": 7},
            {"id": 2, "firstName": "Alan", "lastName": "Turing", "score_math": 10, "score_art": 5},
        ]
    )


def test_select_reorders_and_expands_patterns():
    result = Select(["score_*", "id"]).apply(people())
    assert result.columns == ["score_math", "score_art", "id"]
    assert result.rows[0] == {"score_math": 9, "score_art": 7, "id": 1}


def test_select_with_rename_and_type_selector():
    result = Select(["id", "type:string"], rename={"firstName": "first"}).apply(people())
    assert result.columns == ["id", "first", "lastName"]
    assert result.schema.field("first").dtype.value == "string"


def test_select_errors():
    with pytest.raises(ColumnNotFoundError):
        Select(["id", "nope"]).apply(people())
    assert Select(["id", "nope"], ignore_missing=True).apply(people()).columns == ["id"]
    with pytest.raises(TransformError, match="not among the selected"):
        Select(["id"], rename={"firstName": "x"}).apply(people())
    with pytest.raises(TransformError, match="duplicate"):
        Select(["id", "firstName"], rename={"firstName": "id"}).apply(people())


def test_select_output_schema_matches_apply():
    select = Select(["lastName", "id"])
    assert select.output_schema(people().schema) == select.apply(people()).schema


def test_drop_by_pattern_and_exclusion():
    assert Drop("score_*").apply(people()).columns == ["id", "firstName", "lastName"]
    assert Drop(["*", "!id"]).apply(people()).columns == ["id"]
    with pytest.raises(ColumnNotFoundError):
        Drop("missing").apply(people())
    assert Drop("missing", ignore_missing=True).apply(people()).columns == people().columns


def test_rename_mapping_and_case_styles():
    assert Rename({"id": "person_id"}).apply(people()).columns[0] == "person_id"
    snake = Rename(case="snake").apply(people())
    assert snake.columns == ["id", "first_name", "last_name", "score_math", "score_art"]
    assert snake.rows[1]["last_name"] == "Turing"


def test_rename_validation():
    with pytest.raises(ColumnNotFoundError):
        Rename({"nope": "x"}).apply(people())
    assert Rename({"nope": "x"}, strict=False).apply(people()).columns == people().columns
    with pytest.raises(TransformError, match="duplicate"):
        Rename({"firstName": "id"}).apply(people())
    with pytest.raises(TransformError, match="needs a mapping"):
        Rename()
    with pytest.raises(TransformError, match="case"):
        Rename(case="loud")
