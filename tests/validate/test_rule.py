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
