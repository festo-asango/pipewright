import pytest

from pipewright.core.errors import ConfigError
from pipewright.validate.column_rules import NotNullRule, UniqueRule
from pipewright.validate.rule import Severity
from pipewright.validate.suite import Suite


def make_suite() -> Suite:
    return Suite(
        [
            NotNullRule("id", tags=["keys"]),
            {"type": "unique", "column": "id", "tags": ["keys"]},
            {"type": "range", "column": "amount", "min": 0, "severity": "warning"},
            {"type": "allowed_values", "column": "status", "values": ["a", "b"], "severity": "info"},
        ],
        name="orders",
    )


def test_suite_builds_rules_in_order():
    suite = make_suite()
    assert len(suite) == 4
    assert suite.ids == ["not_null:id", "unique:id", "range:amount", "allowed_values:status"]
    assert isinstance(suite.get("unique:id"), UniqueRule)
    assert "range:amount" in suite
    assert suite.columns() == ["id", "amount", "status"]
    assert suite.required_columns() == {"id", "amount", "status"}
    assert [r.rule_id for r in suite.rules_for("id")] == ["not_null:id", "unique:id"]


def test_duplicate_ids():
    suite = Suite([NotNullRule("id"), NotNullRule("id", where="id > 0")])
    assert suite.ids == ["not_null:id", "not_null:id#2"]
    with pytest.raises(ConfigError, match="duplicate rule id 'x'"):
        Suite([NotNullRule("id", id="x"), NotNullRule("other", id="x")])


def test_invalid_entries_report_position():
    with pytest.raises(ConfigError) as info:
        Suite([{"type": "not_null", "column": "id"}, {"type": "range", "column": "x"}], name="s")
    assert info.value.details["position"] == 1
    assert info.value.details["suite"] == "s"
    with pytest.raises(ConfigError, match="rules or rule configurations"):
        Suite(["not_null"])  # type: ignore[list-item]


def test_defaults_apply_to_configured_rules():
    suite = Suite.from_config({
        "name": "s",
        "defaults": {"severity": "warning"},
        "rules": [{"type": "not_null", "column": "a"}, {"type": "not_null", "column": "b", "severity": "error"}],
    })
    assert [r.severity for r in suite] == [Severity.WARNING, Severity.ERROR]


def test_from_config_validation():
    with pytest.raises(ConfigError, match="unknown key"):
        Suite.from_config({"rulez": []})
    with pytest.raises(ConfigError, match="must be a list"):
        Suite.from_config({"rules": {"type": "not_null"}})
    assert len(Suite.from_config([{"type": "not_null", "column": "a"}])) == 1
