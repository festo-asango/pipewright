"""Validation reports: the collected :class:`CheckResult` objects of one run."""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
from typing import Any, Iterable, Iterator, Mapping

from ..core.errors import ConfigError, ValidationFailed
from .rule import CheckResult, Severity
from .values import format_value

FAIL_ON_POLICIES = ("error", "warning", "info", "never")


def check_policy(fail_on: str) -> str:
    """Validate a ``fail_on`` policy name."""
    policy = str(fail_on).strip().lower()
    if policy == "warn":
        policy = "warning"
    if policy not in FAIL_ON_POLICIES:
        raise ConfigError(
            f"fail_on must be one of {', '.join(FAIL_ON_POLICIES)}, got {fail_on!r}",
            details={"fail_on": fail_on},
        )
    return policy


@dataclasses.dataclass
class ValidationReport:
    """Results of validating one table with one suite.

    ``passed`` is true when no rule of severity ``error`` failed (warnings
    and infos never make a report fail on their own); :meth:`passes` applies
    an arbitrary ``fail_on`` policy.
    """

    suite_name: str
    results: list[CheckResult]
    row_count: int = 0
    dataset: str | None = None
    started_at: _dt.datetime = dataclasses.field(default_factory=lambda: _dt.datetime.now(tz=_dt.timezone.utc))
    duration: float = 0.0
    stopped_early: bool = False
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)

    # -- verdicts -----------------------------------------------------------

    @property
    def passed(self) -> bool:
        return self.passes("error")

    @property
    def clean(self) -> bool:
        """True when every rule passed, whatever its severity."""
        return all(result.passed for result in self.results)

    def passes(self, fail_on: str = "error") -> bool:
        """Whether the report is acceptable under a ``fail_on`` policy."""
        policy = check_policy(fail_on)
        if policy == "never":
            return True
        return not any(result.failed and result.severity.at_least(policy) for result in self.results)

    def failures(self, min_severity: Severity | str = Severity.INFO) -> list[CheckResult]:
        """Failed results at or above ``min_severity`` in suite order."""
        threshold = Severity.parse(min_severity)
        return [r for r in self.results if r.failed and r.severity.at_least(threshold)]

    @property
    def errors(self) -> list[CheckResult]:
        return [r for r in self.results if r.failed and r.severity is Severity.ERROR]

    @property
    def warnings(self) -> list[CheckResult]:
        return [r for r in self.results if r.failed and r.severity is Severity.WARNING]

    @property
    def errored(self) -> list[CheckResult]:
        """Results of rules that could not be evaluated."""
        return [r for r in self.results if r.errored]

    def result(self, rule_id: str) -> CheckResult:
        for result in self.results:
            if result.rule_id == rule_id:
                return result
        raise KeyError(rule_id)

    def __iter__(self) -> Iterator[CheckResult]:
        return iter(self.results)

    def __len__(self) -> int:
        return len(self.results)

    # -- row level view -----------------------------------------------------

    def failing_rows(self, min_severity: Severity | str = Severity.ERROR) -> dict[int, list[str]]:
        """Map row index to the ids of row-level rules it failed (at or above ``min_severity``)."""
        rows: dict[int, list[str]] = {}
        for result in self.failures(min_severity):
            if not result.row_level:
                continue
            for index in result.failing_indices:
                rows.setdefault(index, []).append(result.rule_id)
        return dict(sorted(rows.items()))

    def invalid_row_count(self, min_severity: Severity | str = Severity.ERROR) -> int:
        return len(self.failing_rows(min_severity))

    # -- summaries ----------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        """Counts of rules overall and per severity."""
        by_severity: dict[str, dict[str, int]] = {
            s.value: {"total": 0, "passed": 0, "failed": 0} for s in (Severity.ERROR, Severity.WARNING, Severity.INFO)
        }
        for result in self.results:
            bucket = by_severity[result.severity.value]
            bucket["total"] += 1
            bucket["passed" if result.passed else "failed"] += 1
        failed = sum(1 for r in self.results if r.failed)
        return {
            "rules": len(self.results),
            "passed": len(self.results) - failed,
            "failed": failed,
            "errored": len(self.errored),
            "by_severity": by_severity,
            "invalid_rows": self.invalid_row_count(Severity.INFO),
            "row_count": self.row_count,
        }

    def merge(self, other: "ValidationReport", *, suite_name: str | None = None) -> "ValidationReport":
        """Combine two reports on the same table (e.g. a contract and an ad-hoc suite)."""
        return ValidationReport(
            suite_name=suite_name or f"{self.suite_name}+{other.suite_name}",
            results=[*self.results, *other.results],
            row_count=max(self.row_count, other.row_count),
            dataset=self.dataset or other.dataset,
            started_at=min(self.started_at, other.started_at),
            duration=self.duration + other.duration,
            stopped_early=self.stopped_early or other.stopped_early,
            metadata={**other.metadata, **self.metadata},
        )
