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


def test_unique_nulls(people):
    table = Table.from_rows([{"k": None}, {"k": None}, {"k": 1}])
    assert UniqueRule("k").check(table).passed
    assert UniqueRule("k", ignore_nulls=False).check(table).failing_indices == [0, 1]


def test_unique_rejects_bad_flag():
    with pytest.raises(ConfigError, match="flag"):
        UniqueRule("id", flag="first")


def test_range_inclusive_bounds(people):
    result = RangeRule("age", min=0, max=150).check(people)
    assert result.failing_indices == [1, 2]
    assert result.expected == "[0, 150]"
    assert "fall outside [0, 150]" in result.message


@pytest.mark.parametrize(
    ("inclusive", "failing"),
    [(True, []), (False, [0, 2]), ("min", [2]), ("max", [0]), ("neither", [0, 2])],
)
def test_range_inclusive_variants(inclusive, failing):
    table = Table.from_rows([{"v": 0}, {"v": 5}, {"v": 10}])
    assert RangeRule("v", min=0, max=10, inclusive=inclusive).check(table).failing_indices == failing


def test_range_config_errors():
    with pytest.raises(ConfigError, match="requires 'min', 'max'"):
        RangeRule("v")
    with pytest.raises(ConfigError, match="greater than max"):
        RangeRule("v", min=5, max=1)
    with pytest.raises(ConfigError, match="inclusive"):
        RangeRule("v", min=1, inclusive="sometimes")


def test_allowed_values(people):
    rule = AllowedValuesRule("country", values=["DE", "FR"])
    result = rule.check(people)
    assert result.failing_indices == [1, 4]
    assert result.failing_values == ["de", "US"]
    assert "not in {'DE', 'FR'}" in result.message


def test_allowed_values_options(people):
    assert AllowedValuesRule("country", values=["DE", "FR", "US"], case_sensitive=False).check(people).passed
    strict_nulls = AllowedValuesRule("country", values=["DE", "de", "FR", "US"], allow_null=False)
    assert strict_nulls.check(people).failing_indices == [3]
    padded = Table.from_rows([{"c": " DE "}])
    assert AllowedValuesRule("c", values=["DE"], strip=True).check(padded).passed


def test_allowed_values_validation():
    with pytest.raises(ConfigError, match="list of values"):
        AllowedValuesRule("c", values="DE")
    with pytest.raises(ConfigError, match="must not be empty"):
        AllowedValuesRule("c", values=[])


def test_column_rules_build_from_config(people):
    rule = build_rule({"type": "in_set", "column": "country", "values": ["DE"], "severity": "info"})
    assert isinstance(rule, AllowedValuesRule)
    assert rule.severity.value == "info"
    assert isinstance(build_rule({"type": "primary_key", "columns": ["id"]}), UniqueRule)
