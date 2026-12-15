import pytest

from pipewright.core.errors import ConfigError
from pipewright.core.table import Table
from pipewright.validate.column_rules import AllowedValuesRule, NotNullRule, RangeRule, UniqueRule
from pipewright.validate.rule import build_rule


@pytest.fixture
def people() -> Table:
    return Table.from_rows([
        {"id": 1, "email": "a@x.org", "country": "DE", "age": 34, "name": "Ann"},
        {"id": 2, "email": "B@x.org", "country": "de", "age": -1, "name": "  "},
        {"id": 2, "email": "b@x.org", "country": "FR", "age": 151, "name": None},
        {"id": None, "email": None, "country": None, "age": None, "name": "Dan"},
        {"id": 5, "email": "a@x.org", "country": "US", "age": 18, "name": "Eve"},
    ])


def test_not_null_single_column(people):
    result = NotNullRule("name").check(people)
    assert result.failing_indices == [2]
    assert "1 of 5 rows have null values in name" == result.message


def test_not_null_blank_strings(people):
    result = NotNullRule("name", blank_is_null=True).check(people)
    assert result.failing_indices == [1, 2]
    assert "blank or null" in result.message


def test_not_null_several_columns_reports_missing_names(people):
    result = NotNullRule(columns=["id", "name"]).check(people)
    assert result.failing_indices == [2, 3]
    assert result.failing_values == [["name"], ["id"]]
    assert result.rule_id == "not_null:id,name"


def test_not_null_passes(people):
    result = NotNullRule("id", where="country is not null").check(people)
    assert result.passed
    assert result.checked_count == 4


def test_unique_flags_all_duplicates(people):
    result = UniqueRule("id").check(people)
    assert not result.passed
    assert result.failing_indices == [1, 2]
    assert result.failing_values == [2]
    assert result.details["duplicate_keys"] == 1


def test_unique_flag_duplicates_keeps_first(people):
    result = UniqueRule("id", flag="duplicates").check(people)
    assert result.failing_indices == [2]


def test_unique_case_insensitive_and_composite(people):
    assert UniqueRule("email").check(people).failing_indices == [0, 4]
    folded = UniqueRule("email", case_sensitive=False).check(people)
    assert folded.failing_indices == [0, 1, 2, 4]
    composite = UniqueRule(columns=["id", "email"]).check(people)
    assert composite.passed
