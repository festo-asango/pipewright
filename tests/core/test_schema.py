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


class TestSchema:
    def test_lookup(self):
        schema = make_schema()
        assert schema.names == ["id", "name", "score"]
        assert schema["name"].dtype is DataType.STRING
        assert schema[0].name == "id"
        assert schema.index_of("score") == 2
        assert "id" in schema and "missing" not in schema
        assert schema.get("missing") is None

    def test_missing_column_suggests(self):
        with pytest.raises(ColumnNotFoundError) as info:
            make_schema().field("nmae")
        assert "name" in str(info.value)

    def test_duplicates_rejected(self):
        with pytest.raises(SchemaError):
            Schema([Field("a"), Field("a")])

    def test_of(self):
        assert Schema.of(a="int", b="text").types == [DataType.INT, DataType.STRING]

    def test_select_drop_rename(self):
        schema = make_schema()
        assert schema.select(["score", "id"]).names == ["score", "id"]
        assert schema.drop(["name"]).names == ["id", "score"]
        assert schema.rename({"name": "full_name"}).names == ["id", "full_name", "score"]
        with pytest.raises(ColumnNotFoundError):
            schema.drop(["nope"])

    def test_replace_and_append(self):
        schema = make_schema().replace(Field("score", DataType.INT))
        assert schema.dtype_of("score") is DataType.INT
        assert schema.replace(Field("extra")).names[-1] == "extra"

    def test_merge_widens(self):
        left = Schema.of(a="int", b="string")
        right = Schema.of(a="float", c="bool")
        merged = left.merge(right)
        assert merged.names == ["a", "b", "c"]
        assert merged.dtype_of("a") is DataType.FLOAT
        with pytest.raises(SchemaError):
            left.merge(right, widen=False)

    def test_diff(self):
        old = Schema.of(a="int", b="string")
        new = Schema.of(a="float", c="bool")
        assert old.diff(new) == {"added": ["c"], "removed": ["b"], "changed": ["a"]}

    def test_compatibility(self):
        assert Schema.of(a="string", b="int").is_compatible_with(Schema.of(a="int"))
        assert not Schema.of(a="map").is_compatible_with(Schema.of(a="int"))
        assert not Schema.of(a="int").is_compatible_with(Schema.of(z="int"))

    def test_infer(self):
        rows = [{"a": 1, "b": "x"}, {"a": 2.5, "c": None}]
        schema = Schema.infer(rows)
        assert schema.names == ["a", "b", "c"]
        assert schema.dtype_of("a") is DataType.FLOAT
        assert schema.dtype_of("c") is DataType.ANY

    def test_infer_parse_strings(self):
        schema = Schema.infer([{"n": "1", "d": "2024-01-01"}, {"n": "2", "d": "2024-01-02"}], parse_strings=True)
        assert schema.types == [DataType.INT, DataType.DATE]

    def test_coerce_row_extra_policies(self):
        schema = Schema.of(a="int")
        assert schema.coerce_row({"a": "5", "z": 1}) == {"a": 5}
        assert schema.coerce_row({"a": "5", "z": 1}, extra="keep") == {"a": 5, "z": 1}
        with pytest.raises(SchemaError):
            schema.coerce_row({"a": "5", "z": 1}, extra="error")

    def test_json_round_trip(self):
        schema = make_schema()
        assert Schema.from_json(schema.to_json()) == schema
        assert Schema.from_dict({"a": "int"}) == Schema.of(a="int")
        assert Schema.from_dict(["a:int", {"name": "b"}]).names == ["a", "b"]

    def test_describe(self):
        text = make_schema().describe()
        assert "NOT NULL" in text and "-- exam score" in text
        assert Schema().describe() == "(empty schema)"

    def test_equality_and_hash(self):
        assert make_schema() == make_schema()
        assert hash(make_schema()) == hash(make_schema())
        assert make_schema()[1:].names == ["name", "score"]
