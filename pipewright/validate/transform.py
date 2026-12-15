"""The ``validate`` pipeline transform.

Configured with ``rules`` (a suite, a rule list or a suite mapping), a
``contract`` (a :class:`Contract`, a contract document or a file path), or
both.  ``mode`` decides what happens to the data:

``"fail"``
    Pass the table through unchanged; raise
    :class:`~pipewright.core.errors.ValidationFailed` when the ``fail_on``
    policy is violated.
``"annotate"``
    Add a boolean ``_valid`` column and an ``_errors`` list column naming the
    row-level rules each row failed.  Never raises for row failures.
``"filter"``
    Drop rows failing a row-level rule at or above ``filter_on`` severity.
    The dropped rows (with an ``_errors`` column) are kept in
    :attr:`ValidateTransform.rejected` and in ``ctx.state`` for quarantine.
    Table-level failures (row counts, freshness...) cannot be fixed by
    dropping rows, so they still raise according to ``fail_on``.

After every run the report is available as :attr:`ValidateTransform.last_report`
and, with a context, as ``ctx.state[state_key]["report"]``.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

from ..core.errors import ConfigError, ValidationFailed
from ..core.interfaces import Transform
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType
from .contract import Contract, load_contract
from .report import ValidationReport, check_policy
from .rule import Severity
from .suite import Suite, as_suite
from .validator import Validator

MODES = ("fail", "annotate", "filter")


@TRANSFORMS.register("validate", aliases=("validation", "check_quality"))
class ValidateTransform(Transform):
    """Validate the table flowing through a pipeline step."""

    name = "validate"

    def __init__(
        self,
        rules: Any = None,
        contract: Contract | Mapping[str, Any] | str | os.PathLike[str] | None = None,
        *,
        mode: str = "fail",
        fail_on: str = "error",
        filter_on: str = "error",
        valid_column: str = "_valid",
        errors_column: str = "_errors",
        state_key: str = "validation",
        dataset: str | None = None,
        clock: Any = None,
    ) -> None:
        if rules is None and contract is None:
            raise ConfigError("validate requires 'rules', 'contract' or both")
        if mode not in MODES:
            raise ConfigError(f"validate: mode must be one of {', '.join(MODES)}, got {mode!r}", details={"mode": mode})
        if not valid_column or not errors_column or valid_column == errors_column:
            raise ConfigError("validate: valid_column and errors_column must be distinct, non-empty names")
        self.rules = rules
        self.contract = contract
        self.mode = mode
        self.fail_on = check_policy(fail_on)
        self.filter_on = Severity.parse(filter_on)
        self.valid_column = valid_column
        self.errors_column = errors_column
        self.state_key = state_key
        self.dataset = dataset
        self.clock = clock
        self._suite_cache: Suite | None = None
        self._contract_cache: Contract | None = None
        #: Report of the most recent :meth:`apply` call.
        self.last_report: ValidationReport | None = None
        #: Rows dropped by the most recent ``filter`` run (``None`` in other modes).
        self.rejected: Table | None = None
        if rules is not None:
            self._suite_cache = as_suite(rules, name="validate")

    # -- configuration --------------------------------------------------------

    def _load_contract(self, ctx: Any) -> Contract | None:
        if self.contract is None:
            return None
        if self._contract_cache is None:
            source = self.contract
            if isinstance(source, (str, os.PathLike)) and ctx is not None and hasattr(ctx, "resolve_path"):
                source = ctx.resolve_path(source)
            self._contract_cache = load_contract(source)
        return self._contract_cache

    def suite(self, ctx: Any = None) -> Suite:
        """The combined suite: contract checks first, then the explicit rules."""
        contract = self._load_contract(ctx)
        explicit = self._suite_cache
        if contract is None:
            assert explicit is not None
            return explicit
        combined = contract.suite(clock=self.clock)
        if explicit is not None:
            combined = combined.merge(explicit, name=f"{combined.name}+{explicit.name}")
        return combined

    def output_schema(self, input_schema: Schema) -> Schema | None:
        if self.mode != "annotate":
            return input_schema
        schema = input_schema.replace(Field(self.valid_column, DataType.BOOL, nullable=False))
        return schema.replace(Field(self.errors_column, DataType.LIST, nullable=False))

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {"type": self.name, "mode": self.mode, "fail_on": self.fail_on}
        if self._suite_cache is not None:
            info["rules"] = len(self._suite_cache)
        if isinstance(self.contract, (str, os.PathLike)):
            info["contract"] = os.fspath(self.contract)
        elif self.contract is not None:
            info["contract"] = self._load_contract(None).dataset  # type: ignore[union-attr]
        return info

    # -- execution ------------------------------------------------------------

    def apply(self, table: Table, ctx: Any = None) -> Table:
        contract = self._load_contract(ctx)
        dataset = self.dataset or (contract.dataset if contract is not None else None)
        validator = Validator(self.suite(ctx), fail_on="never", dataset=dataset)
        report = validator.run(table, ctx)
        if contract is not None:
            report.metadata["contract_version"] = contract.version
        self.last_report = report
        self.rejected = None
        if self.mode == "fail":
            self._store(ctx, report, None)
            report.raise_for(self.fail_on)
            return table
        if self.mode == "annotate":
            self._store(ctx, report, None)
            return self._annotate(table, report)
        return self._filter(table, report, ctx)
