import pytest

from pipewright.core.errors import ColumnNotFoundError, SchemaError, TypeCoercionError
from pipewright.core.schema import Field, Schema
from pipewright.core.types import DataType


def make_schema():
    return Schema(
        [
            Field("id", DataType.INT, nullable=False),
            Field("name", DataType.STRING),
            Field("score", DataType.FLOAT, description="exam score"),
        ]
    )


class TestField:
    def test_parses_type_names(self):
        assert Field("x", "integer").dtype is DataType.INT

    def test_rejects_empty_name(self):
        with pytest.raises(SchemaError):
            Field("")

    def test_round_trip(self):
        field = Field("x", DataType.DATE, nullable=False, description="d", metadata={"unit": "day"})
        assert Field.from_dict(field.to_dict()) == field
        assert Field.from_dict(field.to_dict()).metadata == {"unit": "day"}

    def test_from_short_string(self):
        assert Field.from_dict("amount: decimal") == Field("amount", DataType.DECIMAL)

    def test_from_dict_requires_name(self):
        with pytest.raises(SchemaError):
            Field.from_dict({"type": "int"})

    def test_coerce_not_nullable(self):
        with pytest.raises(TypeCoercionError):
            Field("id", DataType.INT, nullable=False).coerce(None)

    def test_with_helpers(self):
        field = Field("a").with_name("b").with_type("int").with_nullable(False).with_metadata(pii=True)
        assert (field.name, field.dtype, field.nullable, field.metadata["pii"]) == ("b", DataType.INT, False, True)
        assert str(field) == "b: int not null"
