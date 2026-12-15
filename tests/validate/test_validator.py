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
