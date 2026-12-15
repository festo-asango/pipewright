import pytest

from pipewright.core import ColumnNotFoundError, Field, Schema
from pipewright.transforms.columns import select_columns

SCHEMA = Schema(
    [
        Field("id", "int"),
        Field("name", "string"),
        Field("price_net", "float"),
        Field("price_gross", "float"),
        Field("created", "date"),
        Field("_internal", "string"),
    ]
)


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("name", ["name"]),
        ("price_*", ["price_net", "price_gross"]),
        ("re:^_", ["_internal"]),
        ("type:numeric", ["id", "price_net", "price_gross"]),
        ("type:temporal", ["created"]),
        (["name", "id"], ["name", "id"]),
        (["*", "!re:^_", "!price_*"], ["id", "name", "created"]),
        ("!id", ["name", "price_net", "price_gross", "created", "_internal"]),
    ],
)
def test_selector_forms(spec, expected):
    assert select_columns(SCHEMA, spec) == expected


def test_explicit_names_keep_given_order_and_dedupe():
    assert select_columns(SCHEMA, ["price_gross", "price_*", "id"]) == ["price_gross", "price_net", "id"]


def test_missing_names_raise_with_suggestion():
    with pytest.raises(ColumnNotFoundError, match="did you mean 'name'"):
        select_columns(SCHEMA, ["nmae"])
    assert select_columns(SCHEMA, ["nmae", "id"], ignore_missing=True) == ["id"]
