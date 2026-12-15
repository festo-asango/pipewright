"""Table-level rules: row counts, schema conformance, expressions and callables."""

from __future__ import annotations

import importlib
from typing import Any, Callable, Mapping, Sequence

from ..core.errors import ConfigError, ExpressionError
from ..core.schema import Schema
from ..core.table import Row, Table
from ..core.types import DataType, can_cast, common_supertype, is_null
from ..expr import CompiledExpr
from .rule import CheckResult, Rule, RowRule, bind_schema, register_rule
from .values import format_value, resolve_columns


@register_rule("row_count", aliases=("count", "rows"))
class RowCountRule(Rule):
    """The number of (selected) rows lies within bounds or equals a value."""

    name = "row_count"
    scope = "table"

    def __init__(
        self,
        *,
        min: int | None = None,
        max: int | None = None,
        equals: int | None = None,
        **common: Any,
    ) -> None:
        for option, value in (("min", min), ("max", max), ("equals", equals)):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ConfigError(f"row_count: {option!r} must be a non-negative integer, got {value!r}")
        if min is None and max is None and equals is None:
            raise ConfigError("row_count requires 'min', 'max' or 'equals'")
        if equals is not None and (min is not None or max is not None):
            raise ConfigError("row_count: 'equals' cannot be combined with 'min' or 'max'")
        if min is not None and max is not None and min > max:
            raise ConfigError(f"row_count: min {min} is greater than max {max}")
        self.min = min
        self.max = max
        self.equals = equals
        super().__init__(**common)

    def expected_text(self) -> str:
        if self.equals is not None:
            return f"exactly {self.equals}"
        if self.min is not None and self.max is not None:
            return f"between {self.min} and {self.max}"
        return f"at least {self.min}" if self.min is not None else f"at most {self.max}"

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        count = len(indices)
        if self.equals is not None:
            passed = count == self.equals
        else:
            passed = (self.min is None or count >= self.min) and (self.max is None or count <= self.max)
        scope = "matching rows" if self.where else "rows"
        message = f"{count} {scope}, expected {self.expected_text()}"
        return self.make_result(passed, message, observed=count, expected=self.expected_text(), checked_count=count)


@register_rule("schema", aliases=("schema_conformance", "columns_match"))
class SchemaRule(Rule):
    """The table's schema conforms to an expected :class:`Schema`.

    In ``strict`` mode (the default) extra columns are errors and types must
    match exactly.  Lenient mode tolerates extra columns and accepts actual
    types that widen to the expected one (``int`` where ``float`` is
    expected) or are ``any``.  ``check_order`` additionally requires the
    expected columns to appear in the same relative order and
    ``check_nullable`` verifies that columns declared ``nullable = false``
    contain no nulls.
    """

    name = "schema"
    scope = "table"

    def __init__(
        self,
        schema: Schema | Mapping[str, Any] | Sequence[Any],
        *,
        strict: bool = True,
        check_types: bool = True,
        check_order: bool = False,
        check_nullable: bool = False,
        ignore_columns: Sequence[str] = (),
        **common: Any,
    ) -> None:
        if isinstance(schema, Schema):
            self.schema = schema
        else:
            try:
                self.schema = Schema.from_dict(schema)
            except Exception as exc:  # noqa: BLE001 - surface any malformed definition as config error
                raise ConfigError(f"schema: invalid expected schema: {exc}") from exc
        self.strict = bool(strict)
        self.check_types = bool(check_types)
        self.check_order = bool(check_order)
        self.check_nullable = bool(check_nullable)
        self.ignore_columns = list(ignore_columns)
        super().__init__(**common)

    def required_columns(self) -> set[str]:
        # Missing columns are what this rule reports, so it never requires any.
        return set()

    def type_matches(self, expected: DataType, actual: DataType) -> bool:
        """Whether an ``actual`` column type satisfies the ``expected`` one."""
        if expected is DataType.ANY or expected is actual:
            return True
        if self.strict:
            return False
        if actual in (DataType.ANY, DataType.NULL):
            return True
        return common_supertype(actual, expected) is expected and can_cast(actual, expected)

    def compare(self, actual: Schema) -> dict[str, Any]:
        """Structured differences between ``actual`` and the expected schema."""
        ignored = set(self.ignore_columns)
        expected_names = [n for n in self.schema.names if n not in ignored]
        missing = [n for n in expected_names if n not in actual]
        extra = [n for n in actual.names if n not in self.schema and n not in ignored]
        mismatched: dict[str, dict[str, str]] = {}
        if self.check_types:
            for name in expected_names:
                field = actual.get(name)
                expected = self.schema.field(name).dtype
                if field is not None and not self.type_matches(expected, field.dtype):
                    mismatched[name] = {"expected": expected.value, "actual": field.dtype.value}
        out_of_order: list[str] = []
        if self.check_order:
            present = [n for n in actual.names if n in self.schema and n not in ignored]
            wanted = [n for n in expected_names if n in actual]
            out_of_order = [a for a, b in zip(present, wanted) if a != b]
        return {"missing": missing, "extra": extra, "mismatched": mismatched, "out_of_order": out_of_order}

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        diff = self.compare(table.schema)
        problems: list[str] = []
        if diff["missing"]:
            problems.append(f"missing column(s): {', '.join(diff['missing'])}")
        if diff["extra"] and self.strict:
            problems.append(f"unexpected column(s): {', '.join(diff['extra'])}")
        for name, types in diff["mismatched"].items():
            problems.append(f"{name} is {types['actual']}, expected {types['expected']}")
        if diff["out_of_order"]:
            problems.append(f"columns out of order starting at {diff['out_of_order'][0]}")
        if self.check_nullable:
            null_counts = self._null_violations(table, indices)
            diff["null_violations"] = null_counts
            for name, count in null_counts.items():
                problems.append(f"{name} is declared not nullable but has {count} null(s)")
        diff["strict"] = self.strict
        passed = not problems
        message = "schema conforms" if passed else "; ".join(problems)
        return self.make_result(
            passed, message, observed=len(problems), expected=[str(f) for f in self.schema],
            failing_count=len(problems), checked_count=len(indices), details=diff,
        )

    def _null_violations(self, table: Table, indices: Sequence[int]) -> dict[str, int]:
        rows = table.rows
        counts: dict[str, int] = {}
        for field in self.schema:
            if field.nullable or field.name not in table.schema or field.name in self.ignore_columns:
                continue
            nulls = sum(1 for i in indices if is_null(rows[i][field.name]))
            if nulls:
                counts[field.name] = nulls
        return counts


@register_rule("expression", aliases=("expr", "check"))
class ExpressionRule(RowRule):
    """Each row satisfies a boolean expression, e.g. ``"end_date >= start_date"``.

    SQL ``CHECK`` constraints treat an unknown (null) outcome as success;
    here ``null_result`` decides (``"fail"`` by default, or ``"pass"``).
    Rows whose evaluation raises an error fail and the first error message is
    kept in the result details.
    """

    name = "expression"

    def __init__(self, expression: str, *, null_result: str = "fail", **common: Any) -> None:
        if not isinstance(expression, str) or not expression.strip():
            raise ConfigError("expression: 'expression' must be a non-empty string")
        if null_result not in ("fail", "pass"):
            raise ConfigError(f"expression: null_result must be 'fail' or 'pass', got {null_result!r}")
        self.expression = expression
        self.null_result = null_result
        self._compiled: CompiledExpr = bind_schema(expression, None, "expression", self.name)
        self._first_error: str | None = None
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return tuple(sorted(self._compiled.columns))

    @property
    def rule_id(self) -> str:
        return self.id or f"{self.name}:{self.expression}"

    def row_passes(self, row: Row) -> bool:
        try:
            outcome = self._compiled.evaluate(row)
        except (ExpressionError, TypeError, ValueError, ArithmeticError) as exc:
            if self._first_error is None:
                self._first_error = str(exc)
            return False
        if outcome is None:
            return self.null_result == "pass"
        return bool(outcome)

    def offending_value(self, row: Row) -> Any:
        return {name: row[name] for name in self.columns}

    def describe_failure(self, failing: int, checked: int) -> str:
        return f"{failing} of {checked} rows violate {self.expression!r}"

    def describe_success(self, checked: int) -> str:
        return f"all {checked} rows satisfy {self.expression!r}"

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        self._first_error = None
        result = super().evaluate(table, indices)
        result.expected = self.expression
        if self._first_error is not None:
            result.details["first_error"] = self._first_error
        return result


@register_rule("custom", aliases=("callable", "python"))
class CustomRule(Rule):
    """Delegate the check to a Python callable.

    ``func`` is a callable or a ``"package.module:function"`` path (handy in
    config files).  With ``level="row"`` it is called with each row and
    returns a truthy value for valid rows.  With ``level="table"`` it is
    called with the table and returns either a boolean, a
    ``(passed, observed)`` tuple, or a ready :class:`CheckResult`.
    """

    name = "custom"

    def __init__(
        self,
        func: Callable[..., Any] | str,
        *,
        level: str = "row",
        column: str | None = None,
        columns: Sequence[str] | str | None = None,
        message: str = "",
        **common: Any,
    ) -> None:
        if level not in ("row", "table"):
            raise ConfigError(f"custom: level must be 'row' or 'table', got {level!r}")
        self.func = func
        self._callable = resolve_callable(func)
        self.level = level
        self.row_level = level == "row"
        self._columns = resolve_columns(column, columns, rule=self.name, required=False)
        self.message = message
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    @property
    def rule_id(self) -> str:
        if self.id:
            return self.id
        label = getattr(self._callable, "__name__", "callable")
        return f"{self.name}:{label}"

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        if self.level == "table":
            return self._evaluate_table(table, indices)
        rows = table.rows
        failing = [i for i in indices if not self._callable(rows[i])]
        checked = len(indices)
        if failing:
            values = [{n: rows[i][n] for n in self._columns} if self._columns else i for i in failing]
            text = self.message or f"{len(failing)} of {checked} rows rejected by {self.rule_id}"
            return self.make_result(False, text, failing_indices=failing, failing_values=values,
                                    observed=len(failing), checked_count=checked)
        return self.make_result(True, f"all {checked} rows accepted by {self.rule_id}", observed=0, checked_count=checked)

    def _evaluate_table(self, table: Table, indices: Sequence[int]) -> CheckResult:
        subject = table if len(indices) == table.num_rows else table.take(indices)
        outcome = self._callable(subject)
        if isinstance(outcome, CheckResult):
            outcome.rule_id = self.rule_id
            outcome.rule_type = self.type_name
            outcome.severity = self.severity
            outcome.columns = self._columns
            return outcome
        observed: Any = None
        if isinstance(outcome, tuple) and len(outcome) == 2:
            outcome, observed = outcome
        passed = bool(outcome)
        default = "custom check passed" if passed else "custom check failed"
        text = default if passed or not self.message else self.message
        if observed is not None:
            text += f" (observed {format_value(observed)})"
        return self.make_result(passed, text, observed=observed, checked_count=len(indices))


def resolve_callable(func: Callable[..., Any] | str) -> Callable[..., Any]:
    """Return ``func`` itself or import a ``"module:attribute"`` reference."""
    if callable(func):
        return func
    if not isinstance(func, str) or ":" not in func:
        raise ConfigError(f"custom: 'func' must be a callable or 'module:function', got {func!r}")
    module_name, _, attribute = func.partition(":")
    try:
        target: Any = importlib.import_module(module_name)
    except ImportError as exc:
        raise ConfigError(f"custom: cannot import module {module_name!r}: {exc}") from exc
    for part in attribute.split("."):
        try:
            target = getattr(target, part)
        except AttributeError:
            raise ConfigError(f"custom: {module_name!r} has no attribute {attribute!r}") from None
    if not callable(target):
        raise ConfigError(f"custom: {func!r} is not callable")
    return target

