import json

import pytest

from pipewright.core.errors import ConfigError, ValidationFailed
from pipewright.core.table import Table
from pipewright.validate import column_rules  # noqa: F401 - registers the rule types used by name
from pipewright.validate.report import check_policy
from pipewright.validate.suite import Suite
from pipewright.validate.validator import Validator, check, validate


@pytest.fixture
def table() -> Table:
    return Table.from_rows([
        {"id": 1, "amount": 10.0, "status": "open"},
        {"id": 2, "amount": -5.0, "status": "open"},
        {"id": 2, "amount": 3.0, "status": "weird"},
    ])


@pytest.fixture
def suite() -> Suite:
    return Suite.from_config({"name": "orders", "rules": [
        {"type": "not_null", "column": "id"},
        {"type": "unique", "column": "id"},
        {"type": "range", "column": "amount", "min": 0, "severity": "warning"},
        {"type": "allowed_values", "column": "status", "values": ["open"], "severity": "info"},
    ]})


def test_run_collects_results(table, suite):
    report = Validator(suite).run(table)
    assert [r.passed for r in report] == [True, False, False, False]
    assert not report.passed and not report.clean
    assert report.row_count == 3
    assert [r.rule_id for r in report.errors] == ["unique:id"]
    assert [r.rule_id for r in report.warnings] == ["range:amount"]
    assert report.result("range:amount").failing_indices == [1]
    with pytest.raises(KeyError):
        report.result("missing")


def test_summary_counts(table, suite):
    summary = Validator(suite).run(table).summary()
    assert summary["rules"] == 4 and summary["failed"] == 3 and summary["passed"] == 1
    assert summary["by_severity"]["error"] == {"total": 2, "passed": 1, "failed": 1}
    assert summary["by_severity"]["warning"] == {"total": 1, "passed": 0, "failed": 1}
    assert summary["invalid_rows"] == 2


@pytest.mark.parametrize(
    ("policy", "raises"),
    [("error", True), ("warning", True), ("info", True), ("never", False)],
)
def test_fail_on_policies(table, suite, policy, raises):
    validator = Validator(suite, fail_on=policy)
    if raises:
        with pytest.raises(ValidationFailed) as info:
            validator.validate(table)
        assert info.value.failures
        assert info.value.details["fail_on"] == policy
    else:
        assert not validator.validate(table).passed


def test_policies_only_count_matching_severities(table):
    soft = Suite([{"type": "range", "column": "amount", "min": 0, "severity": "warning"}])
    report = Validator(soft, fail_on="error").validate(table)
    assert report.passed and not report.clean
    assert report.passes("error") and not report.passes("warning")
    with pytest.raises(ValidationFailed, match="range:amount"):
        Validator(soft, fail_on="warning").validate(table)


def test_invalid_policy():
    with pytest.raises(ConfigError, match="fail_on"):
        check_policy("sometimes")
    assert check_policy("WARN") == "warning"


def test_fail_fast_stops_after_first_error(table):
    suite = Suite([
        {"type": "unique", "column": "id"},
        {"type": "not_null", "column": "id"},
    ])
    report = Validator(suite, fail_fast=True).run(table)
    assert len(report) == 1 and report.stopped_early


def test_failing_rows_by_severity(table, suite):
    report = Validator(suite).run(table)
    assert report.failing_rows() == {1: ["unique:id"], 2: ["unique:id"]}
    assert report.failing_rows("info") == {
        1: ["unique:id", "range:amount"],
        2: ["unique:id", "allowed_values:status"],
    }
    assert report.invalid_row_count("warning") == 2


def test_report_serialisation(table, suite):
    report = Validator(suite, dataset="orders").run(table)
    data = json.loads(report.to_json())
    assert data["dataset"] == "orders" and data["passed"] is False
    assert len(data["results"]) == 4
    assert len(report.to_dict(include_passed=False)["results"]) == 3
    assert data["results"][1]["failing_indices"] == [1, 2]


def test_text_rendering(table):
    report = Validator([{"type": "not_null", "column": "id"}], dataset="orders").run(table)
    text = report.to_text()
    assert text.startswith("Validation PASSED: suite 'suite' on orders (3 rows")
    assert "rules: 1  passed: 1  failed: 0" in text


def test_missing_columns_are_failures_not_exceptions(table):
    report = validate(table, [{"type": "not_null", "column": "nope"}])
    assert not report.passed
    assert report.errored[0].rule_id == "not_null:nope"
    assert report.summary()["errored"] == 1


def test_helpers(table):
    assert check(table, {"type": "unique", "column": "id"}).failing_indices == [1, 2]
    with pytest.raises(ValidationFailed):
        validate(table, [{"type": "unique", "column": "id"}], fail_on="error")
