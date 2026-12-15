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


def test_fail_mode_raises_and_passes_through(users):
    transform = ValidateTransform(rules=RULES)
    with pytest.raises(ValidationFailed) as info:
        transform.apply(users)
    assert {r.rule_id for r in info.value.failures} == {"not_null:email", "unique:id"}
    assert transform.last_report is not None and not transform.last_report.passed

    clean = users.filter(lambda row: row["id"] != 2)
    assert ValidateTransform(rules=RULES)(clean) is clean


def test_fail_mode_respects_policy(users):
    lenient = ValidateTransform(rules=RULES, fail_on="never")
    assert lenient.apply(users) is users
    warnings_only = ValidateTransform(rules=RULES[2:], fail_on="warning")
    with pytest.raises(ValidationFailed):
        warnings_only.apply(users)


def test_annotate_mode(users):
    transform = ValidateTransform(rules=RULES, mode="annotate")
    out = transform.apply(users)
    assert out.columns == ["id", "email", "age", "_valid", "_errors"]
    assert out.column("_valid") == [True, False, False, True]
    assert out.column("_errors") == [[], ["not_null:email"], ["unique:id"], ["range:age"]]
    assert out.schema.dtype_of("_valid") is DataType.BOOL
    assert transform.output_schema(users.schema) == Schema(
        [*users.schema, *out.schema.select(["_valid", "_errors"])]
    )


def test_annotate_threshold_and_column_names(users):
    transform = ValidateTransform(rules=RULES, mode="annotate", filter_on="warning",
                                  valid_column="ok", errors_column="why")
    out = transform.apply(users)
    assert out.column("ok") == [True, False, False, False]
    assert out.column("why")[3] == ["range:age"]


def test_filter_mode_quarantines_rejected_rows(users):
    ctx = RunContext()
    transform = ValidateTransform(rules=RULES, mode="filter")
    out = transform.apply(users, ctx)
    assert out.column("id") == [1, 4]
    assert transform.rejected is not None
    assert transform.rejected.column("id") == [2, 2]
    assert transform.rejected.column("_errors") == [["not_null:email"], ["unique:id"]]
    state = ctx.state["validation"]
    assert state["rejected"] is transform.rejected
    assert state["report"] is transform.last_report
    assert ctx.metrics.counters["validation.rows_rejected"] == 2


def test_filter_mode_raises_for_table_level_failures(users):
    rules = [*RULES, MinRows(10)]
    with pytest.raises(ValidationFailed, match="table-level"):
        ValidateTransform(rules=rules, mode="filter").apply(users)
    out = ValidateTransform(rules=rules, mode="filter", fail_on="never").apply(users)
    assert out.num_rows == 2
