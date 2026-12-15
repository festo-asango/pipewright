import pytest

from pipewright.core.context import RunContext
from pipewright.core.errors import ConfigError, ValidationFailed
from pipewright.core.registry import TRANSFORMS
from pipewright.core.schema import Schema
from pipewright.core.table import Table
from pipewright.core.types import DataType
from pipewright.validate import column_rules  # noqa: F401 - registers the rule types used by name
from pipewright.validate.rule import CheckResult, Rule
from pipewright.validate.transform import ValidateTransform

RULES = [
    {"type": "not_null", "column": "email"},
    {"type": "unique", "column": "id", "flag": "duplicates"},
    {"type": "range", "column": "age", "min": 0, "max": 120, "severity": "warning"},
]


class MinRows(Rule):
    """Table-level rule used to check that filter mode cannot drop its failures."""

    name = "test_min_rows"
    scope = "table"

    def __init__(self, minimum: int, **common) -> None:
        self.minimum = minimum
        super().__init__(**common)

    def evaluate(self, table: Table, indices) -> CheckResult:
        return self.make_result(len(indices) >= self.minimum, f"{len(indices)} rows", observed=len(indices))


@pytest.fixture
def users() -> Table:
    return Table.from_rows([
        {"id": 1, "email": "a@x.org", "age": 30},
        {"id": 2, "email": None, "age": 40},
        {"id": 2, "email": "c@x.org", "age": 50},
        {"id": 4, "email": "d@x.org", "age": 130},
    ])


def test_registered_under_validate():
    assert TRANSFORMS.get("validate") is ValidateTransform
    transform = ValidateTransform.from_options({"type": "validate", "rules": RULES, "mode": "annotate"})
    assert isinstance(transform, ValidateTransform)


def test_option_validation():
    with pytest.raises(ConfigError, match="requires 'rules', 'contract'"):
        ValidateTransform()
    with pytest.raises(ConfigError, match="mode"):
        ValidateTransform(rules=RULES, mode="drop")
    with pytest.raises(ConfigError, match="fail_on"):
        ValidateTransform(rules=RULES, fail_on="sometimes")
    with pytest.raises(ConfigError, match="distinct"):
        ValidateTransform(rules=RULES, valid_column="x", errors_column="x")
    with pytest.raises(ConfigError, match="unknown option"):
        ValidateTransform.from_options({"rules": RULES, "modus": "fail"})
