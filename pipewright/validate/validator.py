"""Run a :class:`Suite` against a table and apply a failure policy.

::

    validator = Validator(suite, fail_on="error")
    report = validator.validate(table)          # raises ValidationFailed on errors
    report = validator.run(table)               # never raises for data problems

With a :class:`~pipewright.core.context.RunContext` the validator publishes
``validation.rule`` events for every failed rule and one
``validation.finished`` event, and records counters in ``ctx.metrics``.
"""

from __future__ import annotations

import datetime as _dt
import time
from typing import Any, Iterable, Mapping

from ..core.table import Table
from .report import ValidationReport, check_policy
from .rule import CheckResult, Rule, Severity
from .suite import RuleLike, Suite, as_suite


class Validator:
    """Applies a suite to tables.

    ``fail_on`` is the policy used by :meth:`validate`: ``"error"`` raises
    when an error-severity rule fails, ``"warning"`` also on warnings,
    ``"info"`` on any failure and ``"never"`` only reports.  ``fail_fast``
    stops after the first failed error-severity rule, skipping the rest.
    """

    def __init__(
        self,
        suite: Suite | Iterable[RuleLike] | Mapping[str, Any],
        *,
        fail_on: str = "error",
        fail_fast: bool = False,
        dataset: str | None = None,
    ) -> None:
        self.suite = as_suite(suite)
        self.fail_on = check_policy(fail_on)
        self.fail_fast = bool(fail_fast)
        self.dataset = dataset

    def run(self, table: Table, ctx: Any = None, *, dataset: str | None = None) -> ValidationReport:
        """Evaluate every rule and return the report without applying the policy."""
        started_at = _dt.datetime.now(tz=_dt.timezone.utc)
        clock = time.perf_counter()
        results: list[CheckResult] = []
        stopped = False
        for rule in self.suite:
            if ctx is not None:
                ctx.check_cancelled()
            result = self._check(rule, table, ctx)
            results.append(result)
            if self.fail_fast and result.failed and result.severity is Severity.ERROR:
                stopped = len(results) < len(self.suite)
                break
        report = ValidationReport(
            suite_name=self.suite.name,
            results=results,
            row_count=table.num_rows,
            dataset=dataset or self.dataset,
            started_at=started_at,
            duration=time.perf_counter() - clock,
            stopped_early=stopped,
        )
        if ctx is not None:
            self._publish(report, ctx)
        return report

    def validate(self, table: Table, ctx: Any = None, *, dataset: str | None = None) -> ValidationReport:
        """Run the suite and raise :class:`ValidationFailed` if the policy is violated."""
        report = self.run(table, ctx, dataset=dataset)
        report.raise_for(self.fail_on)
        return report

    __call__ = validate

    def _check(self, rule: Rule, table: Table, ctx: Any) -> CheckResult:
        result = rule.check(table, ctx)
        if ctx is not None:
            metrics = getattr(ctx, "metrics", None)
            if metrics is not None:
                metrics.observe(f"validation.rule.{rule.type_name}", result.elapsed)
            if result.failed:
                ctx.emit(
                    "validation.rule",
                    rule_id=result.rule_id,
                    rule_type=result.rule_type,
                    severity=result.severity.value,
                    message=result.message,
                    failing_count=result.failing_count,
                )
        return result

    def _publish(self, report: ValidationReport, ctx: Any) -> None:
        summary = report.summary()
        metrics = getattr(ctx, "metrics", None)
        if metrics is not None:
            metrics.incr("validation.runs")
            metrics.incr("validation.rules_checked", summary["rules"])
            metrics.incr("validation.rules_failed", summary["failed"])
            metrics.incr("validation.invalid_rows", summary["invalid_rows"])
        logger = getattr(ctx, "logger", None)
        if logger is not None:
            level = 30 if not report.passed else (20 if not report.clean else 10)
            logger.log(level, "validation of %s: %d/%d rules passed", report.dataset or report.suite_name,
                       summary["passed"], summary["rules"])
        ctx.emit(
            "validation.finished",
            suite=report.suite_name,
            dataset=report.dataset,
            passed=report.passed,
            summary=summary,
        )


def validate(
    table: Table,
    rules: Suite | Iterable[RuleLike] | Mapping[str, Any],
    *,
    fail_on: str = "never",
    ctx: Any = None,
    dataset: str | None = None,
) -> ValidationReport:
    """One-shot validation; by default only reports (``fail_on="never"``)."""
    return Validator(rules, fail_on=fail_on, dataset=dataset).validate(table, ctx)


def check(table: Table, rule: RuleLike) -> CheckResult:
    """Run a single rule (or rule configuration) against ``table``."""
    suite = as_suite([rule])
    return next(iter(suite)).check(table)
