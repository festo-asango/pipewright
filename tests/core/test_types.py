import datetime as dt
import decimal
import math

import pytest

from pipewright.core.errors import TypeCoercionError
from pipewright.core.types import (
    DataType,
    SortKey,
    can_cast,
    coerce,
    common_supertype,
    compare_values,
    format_duration,
    infer_string_type,
    infer_type,
    is_null,
    parse_duration,
    type_of,
)


class TestDataTypeParse:
    @pytest.mark.parametrize(
        "name, expected",
        [
            ("int", DataType.INT),
            ("INTEGER", DataType.INT),
            ("bigint", DataType.INT),
            ("double", DataType.FLOAT),
            ("text", DataType.STRING),
            ("timestamp", DataType.DATETIME),
            ("numeric", DataType.DECIMAL),
            (" bool ", DataType.BOOL),
            (DataType.MAP, DataType.MAP),
        ],
    )
    def test_aliases(self, name, expected):
        assert DataType.parse(name) is expected

    def test_unknown_name(self):
        with pytest.raises(TypeCoercionError):
            DataType.parse("hyperreal")

    def test_properties(self):
        assert DataType.INT.is_numeric
        assert not DataType.STRING.is_numeric
        assert DataType.DATE.is_temporal
        assert DataType.LIST.is_nested
        assert DataType.FLOAT.python_type is float


class TestCoerce:
    @pytest.mark.parametrize(
        "value, dtype, expected",
        [
            ("42", "int", 42),
            ("1,234", "int", 1234),
            ("3.0", "int", 3),
            (True, "int", 1),
            ("2.5", "float", 2.5),
            ("12.5%", "float", 0.125),
            ("yes", "bool", True),
            ("off", "bool", False),
            (0, "bool", False),
            ("$1,200.50", "decimal", decimal.Decimal("1200.50")),
            (1.1, "decimal", decimal.Decimal("1.1")),
            ("2024-02-29", "date", dt.date(2024, 2, 29)),
            ("03/15/2024", "date", dt.date(2024, 3, 15)),
            ("2024-01-01T10:30:00", "datetime", dt.datetime(2024, 1, 1, 10, 30)),
            (dt.date(2024, 1, 1), "datetime", dt.datetime(2024, 1, 1)),
            ("14:05", "time", dt.time(14, 5)),
            ("2:30 pm", "time", dt.time(14, 30)),
            (90, "duration", dt.timedelta(seconds=90)),
            ("[1, 2]", "list", [1, 2]),
            ("a, b", "list", ["a", "b"]),
            ('{"a": 1}', "map", {"a": 1}),
            ([("a", 1)], "map", {"a": 1}),
            (12, "string", "12"),
            (True, "string", "true"),
            (dt.date(2024, 5, 1), "string", "2024-05-01"),
            ("0x00ff", "bytes", b"\x00\xff"),
        ],
    )
    def test_conversions(self, value, dtype, expected):
        assert coerce(value, dtype) == expected

    @pytest.mark.parametrize("value", [None, float("nan"), "", "NULL", "n/a"])
    def test_nulls(self, value):
        assert coerce(value, DataType.INT) is None

    def test_empty_string_stays_string(self):
        assert coerce("", DataType.STRING) == ""

    def test_strict_rejects_lossy(self):
        with pytest.raises(TypeCoercionError):
            coerce(1.5, DataType.INT, strict=True)
        with pytest.raises(TypeCoercionError):
            coerce(dt.datetime(2024, 1, 1, 5), DataType.DATE, strict=True)
        with pytest.raises(TypeCoercionError):
            coerce(2, DataType.BOOL, strict=True)

    def test_lenient_truncates(self):
        assert coerce(1.9, DataType.INT) == 1
        assert coerce("2.7", DataType.INT) == 2

    def test_invalid(self):
        with pytest.raises(TypeCoercionError) as info:
            coerce("abc", DataType.INT)
        assert info.value.target == "int"
        with pytest.raises(TypeCoercionError):
            coerce("maybe", DataType.BOOL)
        with pytest.raises(TypeCoercionError):
            coerce(float("inf"), DataType.INT)

    def test_any_passthrough(self):
        marker = object()
        assert coerce(marker, DataType.ANY) is marker

    def test_epoch_datetime(self):
        value = coerce("1700000000", DataType.DATETIME)
        assert value.tzinfo is not None
        assert value.year == 2023

    def test_infinities(self):
        assert coerce("-inf", DataType.FLOAT) == -math.inf


class TestDurations:
    @pytest.mark.parametrize(
        "text, seconds",
        [
            ("90", 90),
            ("1h 30m", 5400),
            ("2d", 172800),
            ("PT1H", 3600),
            ("P1DT2H", 93600),
            ("-PT30S", -30),
            ("1:02:03", 3723),
            ("1.5s", 1.5),
        ],
    )
    def test_parse(self, text, seconds):
        assert parse_duration(text).total_seconds() == pytest.approx(seconds)

    def test_parse_rejects_garbage(self):
        with pytest.raises(TypeCoercionError):
            parse_duration("soon")

    @pytest.mark.parametrize(
        "delta, text",
        [
            (dt.timedelta(milliseconds=250), "250ms"),
            (dt.timedelta(seconds=5), "5s"),
            (dt.timedelta(days=1, hours=2, minutes=3, seconds=4), "1d 2h 3m 4s"),
            (dt.timedelta(minutes=-2), "-2m"),
        ],
    )
    def test_format(self, delta, text):
        assert format_duration(delta) == text


class TestInference:
    def test_type_of(self):
        assert type_of(True) is DataType.BOOL
        assert type_of(3) is DataType.INT
        assert type_of(dt.datetime.now()) is DataType.DATETIME
        assert type_of(dt.date.today()) is DataType.DATE
        assert type_of(None) is DataType.NULL
        assert type_of((1, 2)) is DataType.LIST
        assert type_of(object()) is DataType.ANY

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("12", DataType.INT),
            ("1.5e3", DataType.FLOAT),
            ("true", DataType.BOOL),
            ("2024-01-01", DataType.DATE),
            ("2024-01-01T00:00:00Z", DataType.DATETIME),
            ("12:30:00", DataType.TIME),
            ("hello", DataType.STRING),
            ("", DataType.NULL),
        ],
    )
    def test_infer_string_type(self, text, expected):
        assert infer_string_type(text) is expected

    def test_infer_type_widens(self):
        assert infer_type([1, 2.5, None]) is DataType.FLOAT
        assert infer_type(["1", "2"], parse_strings=True) is DataType.INT
        assert infer_type(["1", "x"], parse_strings=True) is DataType.STRING
        assert infer_type([None, None]) is DataType.NULL

    def test_common_supertype(self):
        assert common_supertype(DataType.INT, DataType.FLOAT) is DataType.FLOAT
        assert common_supertype(DataType.BOOL, DataType.INT) is DataType.INT
        assert common_supertype(DataType.DECIMAL, DataType.FLOAT) is DataType.FLOAT
        assert common_supertype(DataType.DATE, DataType.DATETIME) is DataType.DATETIME
        assert common_supertype(DataType.INT, DataType.STRING) is DataType.STRING
        assert common_supertype(DataType.LIST, DataType.INT) is DataType.ANY
        assert common_supertype(DataType.NULL, DataType.TIME) is DataType.TIME

    def test_can_cast(self):
        assert can_cast(DataType.STRING, DataType.INT)
        assert can_cast(DataType.INT, DataType.FLOAT)
        assert can_cast(DataType.DATETIME, DataType.TIME)
        assert not can_cast(DataType.DATE, DataType.BOOL)
        assert not can_cast(DataType.MAP, DataType.INT)


class TestOrdering:
    def test_nulls_first(self):
        assert compare_values(None, 1) == -1
        assert compare_values(1, None) == 1
        assert compare_values(None, None) == 0

    def test_mixed_types_do_not_raise(self):
        values = [3, "b", None, 1.5, "a"]
        ordered = sorted(values, key=SortKey)
        assert ordered[0] is None
        assert ordered.index(1.5) < ordered.index(3)

    def test_descending(self):
        assert sorted([1, 3, 2], key=lambda v: SortKey(v, descending=True)) == [3, 2, 1]

    def test_is_null(self):
        assert is_null(float("nan"))
        assert not is_null(0)
