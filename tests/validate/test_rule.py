from typing import Any

import pytest

from pipewright.core.errors import ConfigError
from pipewright.core.registry import RULES
from pipewright.core.table import Row, Table
from pipewright.validate.rule import RowRule, Severity, build_rule, register_rule


class PositiveRule(RowRule):
    name = "test_positive"

    def __init__(self, column: str, *, allow_zero: bool = False, **common: Any) -> None:
        self._columns = (column,)
        self.allow_zero = allow_zero
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def row_passes(self, row: Row) -> bool:
        value = row[self._columns[0]]
        return value is None or value > 0 or (self.allow_zero and value == 0)


@pytest.fixture
def registered():
    with RULES.snapshot():
        register_rule("test_positive", aliases=("positive",))(PositiveRule)
        yield PositiveRule


@pytest.fixture
def table() -> Table:
    return Table.from_rows([
        {"x": 1, "kind": "a"},
        {"x": -2, "kind": "b"},
        {"x": 0, "kind": "a"},
        {"x": None, "kind": "b"},
        {"x": -5, "kind": "a"},
    ])


def test_severity_parse_and_order():
    assert Severity.parse("warn") is Severity.WARNING
    assert Severity.parse("Critical") is Severity.ERROR
    assert Severity.parse(Severity.INFO) is Severity.INFO
    assert Severity.ERROR.at_least("warning")
    assert not Severity.INFO.at_least(Severity.WARNING)
    with pytest.raises(ConfigError, match="unknown severity"):
        Severity.parse("loud")


def test_row_rule_reports_failing_rows(table):
    result = PositiveRule("x").check(table)
    assert not result.passed
    assert result.failing_indices == [1, 2, 4]
    assert result.failing_values == [-2, 0, -5]
    assert result.failing_count == 3
    assert result.checked_count == 5
    assert result.row_level
    assert result.failing_ratio == pytest.approx(0.6)
    assert "3 of 5 rows failed" in result.message


def test_sample_size_limits_values_not_indices(table):
    result = PositiveRule("x", sample_size=1).check(table)
    assert result.failing_values == [-2]
    assert len(result.failing_indices) == 3


def test_where_restricts_rows(table):
    result = PositiveRule("x", where="kind = 'a'").check(table)
    assert result.checked_count == 3
    assert result.failing_indices == [2, 4]


def test_missing_column_produces_error_result(table):
    result = PositiveRule("nope").check(table)
    assert result.failed and result.errored
    assert "nope" in result.error
    assert result.details["missing_columns"] == ["nope"]
    assert result.describe().startswith("ERROR")


def test_missing_where_column_is_reported(table):
    result = PositiveRule("x", where="missing > 1").check(table)
    assert result.errored
    assert result.details["missing_columns"] == ["missing"]


def test_invalid_where_is_config_error():
    with pytest.raises(ConfigError, match="where"):
        PositiveRule("x", where="x >")


def test_rule_id_defaults_and_overrides():
    assert PositiveRule("x").rule_id == "test_positive:x"
    assert PositiveRule("x", id="custom").rule_id == "custom"
    with pytest.raises(ConfigError):
        PositiveRule("x", id="  ")


def test_common_option_validation():
    with pytest.raises(ConfigError, match="sample_size"):
        PositiveRule("x", sample_size=-1)
    rule = PositiveRule("x", tags="critical", severity="info")
    assert rule.tags == ("critical",)
    assert rule.severity is Severity.INFO


def test_build_rule_from_config(registered, table):
    rule = build_rule({"type": "positive", "column": "x", "allow_zero": True, "severity": "warning"})
    assert isinstance(rule, PositiveRule)
    assert rule.allow_zero and rule.severity is Severity.WARNING
    assert rule.check(table).failing_indices == [1, 4]


def test_build_rule_errors(registered):
    with pytest.raises(ConfigError, match="requires a 'type'"):
        build_rule({"column": "x"})
    with pytest.raises(ConfigError, match="no rule named 'postive'; did you mean 'positive'"):
        build_rule({"type": "postive", "column": "x"})
    with pytest.raises(ConfigError, match="missing required option"):
        build_rule({"type": "positive"})
    with pytest.raises(ConfigError, match="unknown option") as info:
        build_rule({"type": "positive", "column": "x", "colour": "red"})
    assert info.value.details["rule_type"] == "positive"
    with pytest.raises(ConfigError, match="mapping"):
        build_rule(["not", "a", "mapping"])  # type: ignore[arg-type]
