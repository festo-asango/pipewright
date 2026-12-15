"""Rule model: severities, check results and the :class:`Rule` base class.

A rule inspects a :class:`~pipewright.core.table.Table` and produces a
:class:`CheckResult`.  Concrete rules register in
:data:`~pipewright.core.registry.RULES` under their ``name`` and can be built
from plain dictionaries::

    rule = build_rule({"type": "not_null", "column": "id", "severity": "warning"})
    result = rule.check(table)

Every rule accepts a set of common options (``id``, ``severity``,
``description``, ``tags``, ``sample_size`` and ``where``) in addition to its
own.  ``where`` is a row-level expression restricting the rows the rule looks
at, e.g. ``{"type": "not_null", "column": "shipped_at", "where": "status = 'shipped'"}``.
"""

from __future__ import annotations

import abc
import dataclasses
import enum
import inspect
import time
from typing import Any, ClassVar, Iterable, Mapping, Sequence

from ..core.errors import Cancelled, ConfigError, ExpressionError, NotFoundError, PipewrightError, suggest
from ..core.interfaces import Configurable
from ..core.registry import RULES
from ..core.schema import Schema
from ..core.table import Row, Table
from ..expr import CompiledExpr, compile_expr
from .values import format_value, jsonable

COMMON_OPTIONS: tuple[str, ...] = ("id", "severity", "description", "tags", "sample_size", "where")


class Severity(str, enum.Enum):
    """How serious a failed rule is; ordered ``INFO < WARNING < ERROR``."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    def __str__(self) -> str:
        return self.value

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]

    def at_least(self, other: "Severity | str") -> bool:
        """True if this severity is as serious as ``other`` or more."""
        return self.rank >= Severity.parse(other).rank

    @classmethod
    def parse(cls, value: "Severity | str") -> "Severity":
        """Resolve a severity name; accepts ``warn``, ``critical`` and ``fatal`` too."""
        if isinstance(value, Severity):
            return value
        key = str(value).strip().lower()
        key = _SEVERITY_ALIASES.get(key, key)
        try:
            return cls(key)
        except ValueError:
            raise ConfigError(
                f"unknown severity {value!r}; expected one of: error, warning, info",
                details={"severity": value},
            ) from None


_SEVERITY_RANK = {Severity.INFO: 0, Severity.WARNING: 1, Severity.ERROR: 2}
_SEVERITY_ALIASES = {"warn": "warning", "critical": "error", "fatal": "error", "err": "error", "information": "info"}


@dataclasses.dataclass
class CheckResult:
    """Outcome of running one rule against one table.

    ``failing_indices`` lists every offending row (indices into the checked
    table) for row-level rules; ``failing_values`` is only a sample.
    ``observed`` holds the metric a rule measured (a ratio, a row count, a
    mean...) and ``expected`` describes the threshold it was compared with.
    ``error`` is set when the rule could not be evaluated at all, for example
    because a column is missing.
    """

    rule_id: str
    rule_type: str
    passed: bool
    severity: Severity = Severity.ERROR
    columns: tuple[str, ...] = ()
    message: str = ""
    failing_count: int = 0
    failing_indices: list[int] = dataclasses.field(default_factory=list)
    failing_values: list[Any] = dataclasses.field(default_factory=list)
    observed: Any = None
    expected: Any = None
    checked_count: int = 0
    row_level: bool = False
    error: str | None = None
    elapsed: float = 0.0
    details: dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return not self.passed

    @property
    def errored(self) -> bool:
        """True if the rule raised instead of producing a verdict."""
        return self.error is not None

    @property
    def failing_ratio(self) -> float:
        """Share of checked rows that failed (``0.0`` when nothing was checked)."""
        return self.failing_count / self.checked_count if self.checked_count else 0.0

    def describe(self) -> str:
        """One-line summary such as ``FAIL [error] not_null:id - 3 of 10 rows are null``."""
        status = "PASS" if self.passed else ("ERROR" if self.errored else "FAIL")
        text = f"{status} [{self.severity.value}] {self.rule_id}"
        if self.message:
            text += f" - {self.message}"
        return text

    def to_dict(self, *, max_indices: int | None = 100) -> dict[str, Any]:
        """JSON-serialisable form; ``failing_indices`` is truncated to ``max_indices``."""
        indices = self.failing_indices if max_indices is None else self.failing_indices[:max_indices]
        data: dict[str, Any] = {
            "rule_id": self.rule_id,
            "rule_type": self.rule_type,
            "passed": self.passed,
            "severity": self.severity.value,
            "columns": list(self.columns),
            "message": self.message,
            "failing_count": self.failing_count,
            "checked_count": self.checked_count,
            "failing_indices": list(indices),
            "failing_values": jsonable(self.failing_values),
            "observed": jsonable(self.observed),
            "expected": jsonable(self.expected),
            "row_level": self.row_level,
            "elapsed": round(self.elapsed, 6),
        }
        if len(indices) < len(self.failing_indices):
            data["failing_indices_truncated"] = True
        if self.error is not None:
            data["error"] = self.error
        if self.details:
            data["details"] = jsonable(self.details)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CheckResult":
        """Rebuild a result from :meth:`to_dict` output (values stay JSON-typed)."""
        try:
            return cls(
                rule_id=str(data["rule_id"]),
                rule_type=str(data.get("rule_type", "")),
                passed=bool(data["passed"]),
                severity=Severity.parse(data.get("severity", "error")),
                columns=tuple(data.get("columns", ())),
                message=str(data.get("message", "")),
                failing_count=int(data.get("failing_count", 0)),
                failing_indices=[int(i) for i in data.get("failing_indices", ())],
                failing_values=list(data.get("failing_values", ())),
                observed=data.get("observed"),
                expected=data.get("expected"),
                checked_count=int(data.get("checked_count", 0)),
                row_level=bool(data.get("row_level", False)),
                error=data.get("error"),
                elapsed=float(data.get("elapsed", 0.0)),
                details=dict(data.get("details", {})),
            )
        except KeyError as exc:
            raise ConfigError(f"check result is missing field {exc.args[0]!r}") from None


class Rule(Configurable, abc.ABC):
    """Base class of every validation rule.

    Subclasses set ``name`` (the registry key), declare their own options as
    constructor parameters and forward the common options with ``**common``.
    They implement :meth:`evaluate`, which receives the table and the indices
    of the rows selected by ``where``.  Option values are stored as
    attributes with the same names so :meth:`to_config` can reproduce the
    configuration.
    """

    name: ClassVar[str] = ""
    #: ``"column"`` for rules about specific columns, ``"table"`` otherwise.
    scope: ClassVar[str] = "column"
    #: True when ``failing_indices`` identify individually invalid rows.
    row_level: bool = False

    def __init__(
        self,
        *,
        id: str | None = None,
        severity: Severity | str = Severity.ERROR,
        description: str = "",
        tags: Sequence[str] | str = (),
        sample_size: int = 5,
        where: str | None = None,
    ) -> None:
        if id is not None and (not isinstance(id, str) or not id.strip()):
            raise ConfigError(f"{self.type_name}: rule id must be a non-empty string", details={"id": id})
        self.id = id
        self.severity = Severity.parse(severity)
        self.description = str(description)
        self.tags: tuple[str, ...] = (tags,) if isinstance(tags, str) else tuple(str(t) for t in tags)
        if not isinstance(sample_size, int) or isinstance(sample_size, bool) or sample_size < 0:
            raise ConfigError(f"{self.type_name}: sample_size must be a non-negative integer", details={"sample_size": sample_size})
        self.sample_size = sample_size
        self.where = where
        self._where_expr: CompiledExpr | None = None
        if where is not None:
            if not isinstance(where, str) or not where.strip():
                raise ConfigError(f"{self.type_name}: 'where' must be a non-empty expression string")
            try:
                self._where_expr = compile_expr(where)
            except ExpressionError as exc:
                raise ConfigError(f"{self.type_name}: invalid 'where' expression: {exc}", details={"where": where}) from exc

    # -- configuration ------------------------------------------------------

    @classmethod
    def option_names(cls) -> tuple[list[str], list[str]]:
        """Own constructor options plus the options shared by all rules."""
        required, optional = super().option_names()
        for option in COMMON_OPTIONS:
            if option not in required and option not in optional:
                optional.append(option)
        return required, optional

    @classmethod
    def accepts_extra_options(cls) -> bool:
        return False

    @property
    def type_name(self) -> str:
        return self.name or type(self).__name__

    @property
    def columns(self) -> tuple[str, ...]:
        """Columns this rule reads (without those referenced by ``where``)."""
        return ()

    @property
    def rule_id(self) -> str:
        """Explicit ``id`` or a default derived from the type and columns."""
        if self.id:
            return self.id
        if self.columns:
            return f"{self.type_name}:{','.join(self.columns)}"
        return self.type_name

    def required_columns(self) -> set[str]:
        """Every column that must exist for the rule to run, ``where`` included."""
        needed = set(self.columns)
        if self._where_expr is not None:
            needed |= set(self._where_expr.columns)
        return needed

    def to_config(self) -> dict[str, Any]:
        """Configuration dictionary that :func:`build_rule` turns back into this rule.

        Only options that differ from their defaults are included.  Rules
        accepting ``column``/``columns`` are written with ``column`` for a
        single column and ``columns`` otherwise.
        """
        config: dict[str, Any] = {"type": self.type_name}
        defaults = self._option_defaults()
        if "column" in defaults or "columns" in defaults:
            if len(self.columns) == 1 and "column" in defaults:
                config["column"] = self.columns[0]
            elif self.columns:
                config["columns"] = list(self.columns)
        for option, default in defaults.items():
            if option in ("column", "columns") or not hasattr(self, option):
                continue
            value = getattr(self, option)
            if option == "severity":
                value = self.severity.value
                default = Severity.parse(default).value
            elif option == "tags":
                value = list(self.tags)
                default = list(default)
            if default is not inspect.Parameter.empty and _same(value, default):
                continue
            config[option] = _config_value(value)
        return config

    @classmethod
    def _option_defaults(cls) -> dict[str, Any]:
        """Constructor parameters of the class hierarchy mapped to their defaults."""
        defaults: dict[str, Any] = {}
        for klass in reversed(cls.__mro__):
            init = klass.__dict__.get("__init__")
            if init is None or not issubclass(klass, Rule):
                continue
            for param in inspect.signature(init).parameters.values():
                if param.kind in (param.VAR_KEYWORD, param.VAR_POSITIONAL) or param.name == "self":
                    continue
                defaults[param.name] = param.default
        return defaults

    def describe(self) -> str:
        """Human-readable summary used in reports and suite listings."""
        return self.description or self.rule_id

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.rule_id} [{self.severity.value}]>"

    # -- evaluation ---------------------------------------------------------

    def check(self, table: Table, ctx: Any = None) -> CheckResult:
        """Run the rule; never raises for data problems or missing columns."""
        started = time.perf_counter()
        try:
            missing = sorted(name for name in self.required_columns() if name not in table.schema)
            if missing:
                result = self.error_result(
                    f"missing column(s): {', '.join(missing)}",
                    details={"missing_columns": missing},
                )
            else:
                result = self.evaluate(table, self.select_rows(table))
        except Cancelled:
            raise
        except PipewrightError as exc:
            result = self.error_result(exc.message, details=exc.details)
        except (TypeError, ValueError, ArithmeticError) as exc:
            result = self.error_result(f"{type(exc).__name__}: {exc}")
        result.elapsed = time.perf_counter() - started
        return result

    def select_rows(self, table: Table) -> list[int]:
        """Indices of the rows the rule applies to (all rows without ``where``)."""
        if self._where_expr is None:
            return list(range(table.num_rows))
        expr = self._where_expr
        selected = []
        for index, row in enumerate(table.rows):
            outcome = expr.evaluate(row)
            # A null condition (SQL "unknown") does not select the row.
            if outcome is not None and bool(outcome):
                selected.append(index)
        return selected

    @abc.abstractmethod
    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        """Check the rows at ``indices`` of ``table`` and build a result."""

    # -- result helpers -------------------------------------------------------

    def make_result(
        self,
        passed: bool,
        message: str,
        *,
        failing_indices: Iterable[int] = (),
        failing_values: Iterable[Any] = (),
        failing_count: int | None = None,
        observed: Any = None,
        expected: Any = None,
        checked_count: int = 0,
        details: Mapping[str, Any] | None = None,
    ) -> CheckResult:
        """Build a :class:`CheckResult` carrying this rule's identity."""
        indices = list(failing_indices)
        sample = []
        for value in failing_values:
            if len(sample) >= self.sample_size:
                break
            sample.append(value)
        return CheckResult(
            rule_id=self.rule_id,
            rule_type=self.type_name,
            passed=passed,
            severity=self.severity,
            columns=self.columns,
            message=message,
            failing_count=len(indices) if failing_count is None else failing_count,
            failing_indices=indices,
            failing_values=sample,
            observed=observed,
            expected=expected,
            checked_count=checked_count,
            row_level=self.row_level,
            details=dict(details or {}),
        )

    def error_result(self, message: str, *, details: Mapping[str, Any] | None = None) -> CheckResult:
        """Result for a rule that could not be evaluated."""
        result = self.make_result(False, f"rule could not be evaluated: {message}", details=details)
        result.error = message
        return result


class RowRule(Rule):
    """Rule that judges each selected row independently.

    Subclasses implement :meth:`row_passes` and usually
    :meth:`describe_failure`; ``failing_values`` defaults to the value of the
    rule's column (or a tuple for several columns).
    """

    row_level = True

    @abc.abstractmethod
    def row_passes(self, row: Row) -> bool:
        """Whether ``row`` satisfies the rule."""

    def offending_value(self, row: Row) -> Any:
        columns = self.columns
        if not columns:
            return None
        if len(columns) == 1:
            return row[columns[0]]
        return tuple(row[name] for name in columns)

    def describe_failure(self, failing: int, checked: int) -> str:
        return f"{failing} of {checked} rows failed"

    def describe_success(self, checked: int) -> str:
        return f"all {checked} rows passed"

    def examples_in_message(self) -> bool:
        """Whether failure messages should quote a few offending values."""
        return True

    def prepare(self, table: Table) -> None:
        """Hook called once before rows are checked (e.g. to resolve column types)."""

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        self.prepare(table)
        rows = table.rows
        failing: list[int] = []
        values: list[Any] = []
        for index in indices:
            row = rows[index]
            if not self.row_passes(row):
                failing.append(index)
                if len(values) < self.sample_size:
                    values.append(self.offending_value(row))
        checked = len(indices)
        if failing:
            message = self.describe_failure(len(failing), checked)
            if values and self.examples_in_message():
                message += "; e.g. " + ", ".join(format_value(v) for v in values[:3])
            return self.make_result(
                False, message, failing_indices=failing, failing_values=values,
                observed=len(failing), checked_count=checked,
            )
        return self.make_result(True, self.describe_success(checked), observed=0, checked_count=checked)


def register_rule(name: str | None = None, *, aliases: tuple[str, ...] = ()) -> Any:
    """Class decorator registering a rule in :data:`RULES`."""
    return RULES.register(name, aliases=aliases)


def rule_class(type_name: str) -> type[Rule]:
    """Look up a registered rule class, raising :class:`ConfigError` if unknown."""
    try:
        cls = RULES.get(type_name)
    except NotFoundError:
        candidates = [*RULES.names(), *(alias for name in RULES.names() for alias in RULES.aliases_of(name))]
        hint = suggest(type_name, candidates)
        message = f"no rule named {type_name!r}" + (f"; did you mean {hint!r}?" if hint else "")
        raise ConfigError(message, details={"rule_type": type_name, "available": RULES.names()}) from None
    if not (isinstance(cls, type) and issubclass(cls, Rule)):
        raise ConfigError(f"registered rule {type_name!r} is not a Rule subclass", details={"rule_type": type_name})
    return cls


def build_rule(config: Rule | Mapping[str, Any], **overrides: Any) -> Rule:
    """Create a rule from a configuration dictionary.

    The rule type comes from the ``type`` key (``rule`` is accepted as an
    alias).  An existing :class:`Rule` is returned unchanged unless
    ``overrides`` are given, in which case it is rebuilt from its config.
    """
    if isinstance(config, Rule):
        if not overrides:
            return config
        config = config.to_config()
    if not isinstance(config, Mapping):
        raise ConfigError(f"rule configuration must be a mapping, got {type(config).__name__}")
    options = dict(config)
    options.update(overrides)
    type_name = options.pop("type", None) or options.pop("rule", None)
    if not type_name or not isinstance(type_name, str):
        raise ConfigError("rule configuration requires a 'type'", details={"config": jsonable(dict(config))})
    cls = rule_class(type_name)
    try:
        rule = cls.from_options(options)
    except ConfigError as exc:
        raise exc.with_details(rule_type=type_name)
    assert isinstance(rule, Rule)
    return rule


def build_rules(configs: Iterable[Rule | Mapping[str, Any]]) -> list[Rule]:
    """Build several rules, adding the list position to configuration errors."""
    rules = []
    for position, config in enumerate(configs):
        try:
            rules.append(build_rule(config))
        except ConfigError as exc:
            raise exc.with_details(position=position)
    return rules


def bind_schema(expression: str, schema: Schema | None, option: str, rule: str) -> CompiledExpr:
    """Compile ``expression`` for ``rule``, converting syntax errors to :class:`ConfigError`."""
    try:
        return compile_expr(expression, schema)
    except ExpressionError as exc:
        raise ConfigError(f"{rule}: invalid {option} expression: {exc}", details={option: expression}) from exc


def _same(value: Any, default: Any) -> bool:
    try:
        return bool(value == default)
    except Exception:  # noqa: BLE001 - incomparable option values are simply "different"
        return False


def _config_value(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_config_value(v) for v in value]
    if isinstance(value, Schema):
        return value.to_dict()
    if isinstance(value, Table):
        return value.to_dicts()
    if isinstance(value, enum.Enum):
        return value.value
    return value
