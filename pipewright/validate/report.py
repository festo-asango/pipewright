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

    def raise_for(self, fail_on: str = "error") -> None:
        """Raise :class:`ValidationFailed` if the report violates ``fail_on``."""
        policy = check_policy(fail_on)
        if self.passes(policy):
            return
        offending = self.failures(policy)
        names = ", ".join(r.rule_id for r in offending[:5])
        if len(offending) > 5:
            names += f" and {len(offending) - 5} more"
        target = f" for {self.dataset!r}" if self.dataset else ""
        raise ValidationFailed(
            f"validation{target} failed: {len(offending)} rule(s) at or above {policy!r} failed ({names})",
            failures=offending,
            details={"suite": self.suite_name, "fail_on": policy, "summary": self.summary()},
        )

    # -- serialisation --------------------------------------------------------

    def to_dict(self, *, max_indices: int | None = 100, include_passed: bool = True) -> dict[str, Any]:
        results = self.results if include_passed else [r for r in self.results if r.failed]
        return {
            "suite": self.suite_name,
            "dataset": self.dataset,
            "passed": self.passed,
            "clean": self.clean,
            "row_count": self.row_count,
            "started_at": self.started_at.isoformat(),
            "duration": round(self.duration, 6),
            "stopped_early": self.stopped_early,
            "summary": self.summary(),
            "results": [r.to_dict(max_indices=max_indices) for r in results],
            "metadata": dict(self.metadata),
        }

    def to_json(self, *, indent: int | None = 2, max_indices: int | None = 100) -> str:
        return json.dumps(self.to_dict(max_indices=max_indices), indent=indent, default=str)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ValidationReport":
        try:
            started = _dt.datetime.fromisoformat(data["started_at"]) if data.get("started_at") else None
            return cls(
                suite_name=str(data.get("suite", "suite")),
                results=[CheckResult.from_dict(r) for r in data.get("results", [])],
                row_count=int(data.get("row_count", 0)),
                dataset=data.get("dataset"),
                started_at=started or _dt.datetime.now(tz=_dt.timezone.utc),
                duration=float(data.get("duration", 0.0)),
                stopped_early=bool(data.get("stopped_early", False)),
                metadata=dict(data.get("metadata", {})),
            )
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"invalid validation report: {exc}") from exc

    @classmethod
    def from_json(cls, text: str) -> "ValidationReport":
        try:
            return cls.from_dict(json.loads(text))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"invalid validation report JSON: {exc.msg}") from exc

    def to_text(self, *, verbose: bool = False, max_values: int = 3) -> str:
        """Plain-text rendering for terminals and logs.

        Failed rules are listed with their message and a few failing values;
        passed rules are listed only when ``verbose`` is set.
        """
        summary = self.summary()
        status = "PASSED" if self.passed else "FAILED"
        subject = f" on {self.dataset}" if self.dataset else ""
        lines = [
            f"Validation {status}: suite {self.suite_name!r}{subject} ({self.row_count} rows, {self.duration * 1000:.1f} ms)",
            f"  rules: {summary['rules']}  passed: {summary['passed']}  failed: {summary['failed']}"
            + (f"  errored: {summary['errored']}" if summary["errored"] else ""),
        ]
        severity_parts = []
        for level, counts in summary["by_severity"].items():
            if counts["total"]:
                severity_parts.append(f"{level} {counts['failed']}/{counts['total']} failed")
        if severity_parts:
            lines.append("  " + ", ".join(severity_parts))
        if self.stopped_early:
            lines.append("  stopped early after the first error")
        shown = self.results if verbose else self.failures()
        if shown:
            lines.append("")
        for result in _ordered(shown):
            lines.append("  " + result.describe())
            if result.failed and result.failing_values and max_values > 0:
                sample = ", ".join(format_value(v, 40) for v in result.failing_values[:max_values])
                lines.append(f"      failing values: {sample}")
            if result.failed and result.row_level and result.failing_indices:
                head = ", ".join(str(i) for i in result.failing_indices[:max_values * 3])
                more = "" if len(result.failing_indices) <= max_values * 3 else ", ..."
                lines.append(f"      rows: {head}{more}")
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.to_text()


def _ordered(results: Iterable[CheckResult]) -> list[CheckResult]:
    """Failures first, most severe first, otherwise in suite order."""
    indexed = list(enumerate(results))
    indexed.sort(key=lambda item: (item[1].passed, -item[1].severity.rank, item[0]))
    return [result for _, result in indexed]
