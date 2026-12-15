import pytest

from pipewright.core import DataType, RunContext, Table, TransformError
from pipewright.transforms.dedupe import Dedupe


def events() -> Table:
    return Table.from_rows(
        [
            {"user": "a", "email": "A@x.io ", "ts": 1},
            {"user": "b", "email": "b@x.io", "ts": 2},
            {"user": "a", "email": "a@x.io", "ts": 3},
            {"user": "c", "email": "c@x.io", "ts": 4},
            {"user": "a", "email": "a@x.io", "ts": 2},
        ]
    )


def test_dedupe_keep_first_and_last_preserve_input_order():
    assert Dedupe("user").apply(events()).column("ts") == [1, 2, 4]
    assert Dedupe("user", keep="last").apply(events()).column("ts") == [2, 4, 2]


def test_dedupe_keep_none_drops_all_duplicates():
    assert Dedupe("user", keep="none").apply(events()).column("user") == ["b", "c"]


def test_dedupe_order_by_chooses_survivor():
    result = Dedupe("user", order_by="ts desc").apply(events())
    assert result.column("ts") == [2, 3, 4]


def test_dedupe_normalised_keys_and_count_column():
    ctx = RunContext()
    result = Dedupe("email", ignore_case=True, trim=True, count_column="copies").apply(events(), ctx)
    assert result.column("email") == ["A@x.io ", "b@x.io", "c@x.io"]
    assert result.column("copies") == [3, 1, 1]
    assert result.schema.field("copies").dtype is DataType.INT
    assert ctx.metrics.counters["transform.dedupe.duplicates_removed"] == 2


def test_dedupe_validation():
    with pytest.raises(TransformError, match="keep"):
        Dedupe("user", keep="any")
    with pytest.raises(TransformError, match="no effect"):
        Dedupe("user", keep="none", order_by="ts")
