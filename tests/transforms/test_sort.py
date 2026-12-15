import pytest

from pipewright.core import ColumnNotFoundError, Table, TransformError
from pipewright.transforms.sort import Sort


def scores() -> Table:
    return Table.from_rows(
        [
            {"name": "bea", "team": "red", "points": 7},
            {"name": "Al", "team": "blue", "points": None},
            {"name": "cy", "team": "red", "points": 9},
            {"name": "Dee", "team": None, "points": 7},
            {"name": "eve", "team": "blue", "points": 3},
        ]
    )


def test_sort_single_key_nulls_first_by_default():
    assert Sort("points").apply(scores()).column("name") == ["Al", "eve", "bea", "Dee", "cy"]


def test_sort_descending_puts_nulls_last_and_is_stable():
    assert Sort("points", descending=True).apply(scores()).column("name") == ["cy", "bea", "Dee", "eve", "Al"]


def test_sort_multi_key_string_syntax():
    result = Sort(["team asc nulls last", "points desc"]).apply(scores())
    assert result.column("name") == ["eve", "Al", "cy", "bea", "Dee"]


def test_sort_per_key_flags_and_explicit_nulls():
    result = Sort(["team", "points"], descending=[True, False], nulls="first").apply(scores())
    assert result.column("name") == ["Dee", "bea", "cy", "Al", "eve"]


def test_sort_errors():
    with pytest.raises(ColumnNotFoundError):
        Sort("rank").apply(scores())
    with pytest.raises(TransformError, match="flags"):
        Sort(["a", "b"], descending=[True])
    with pytest.raises(TransformError, match="exactly one"):
        Sort({"descending": True})
