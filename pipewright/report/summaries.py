"""Ready-made reports for tables, pipeline runs and validation results.

The builders accept plain dictionaries so this package does not depend on
the pipeline or validation packages:

* :func:`run_summary` expects ``{"run_id", "pipeline", "status",
  "started_at", "finished_at", "steps": [{"name", "status", "duration",
  "rows_in", "rows_out", "error"}]}`` (timestamps may be datetimes, ISO
  strings or epoch seconds; durations timedeltas or seconds).
* :func:`validation_summary` expects ``{"passed", "results": [{"rule",
  "severity", "passed", "failing_rows", "message"}]}``.

Missing required keys raise :class:`~pipewright.core.errors.ConfigError`
naming the key and where it was expected.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.errors import ConfigError
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType, is_null
from .chartspec import bar_chart, histogram_chart
from .colfmt import format_value
from .document import Report
from .inline import code, escape_inline
from .numfmt import format_integer, format_number, format_percent
from .stats import table_stats
from .timefmt import format_duration, to_datetime, to_timedelta

SEVERITY_RANK = {"critical": 0, "error": 1, "warning": 2, "warn": 2, "info": 3}
_OK_STATUSES = frozenset({"success", "succeeded", "ok", "passed", "completed", "done"})


def _require(data: Any, keys: Sequence[str], where: str) -> None:
    if not isinstance(data, Mapping):
        raise ConfigError(f"{where} must be a mapping, got {type(data).__name__}")
    missing = [k for k in keys if k not in data]
    if missing:
        raise ConfigError(f"{where} is missing key(s): {', '.join(missing)}", details={"missing": missing, "where": where})


def _plural(count: int, word: str) -> str:
    return f"{format_integer(count)} {word}{'' if count == 1 else 's'}"


def table_summary(table: Table, *, title: str = "Table summary", sample_rows: int = 5, top_values: int = 3, charts: int = 4) -> Report:
    """Schema, row count, per-column statistics and sample rows of ``table``.

    ``charts`` limits how many numeric columns get a distribution histogram
    (``0`` disables them).
    """
    stats = table_stats(table, top=top_values)
    report = Report(title)
    total_nulls = sum(s.nulls for s in stats)
    cells = table.num_rows * table.num_columns
    report.key_values(
        [
            ("Rows", table.num_rows),
            ("Columns", table.num_columns),
            ("Null cells", f"{format_integer(total_nulls)} ({format_percent(total_nulls / cells if cells else 0.0)})"),
        ]
    )
    with report.section("Schema") as schema:
        fields = [{"column": f.name, "type": f.dtype.value, "nullable": f.nullable, "description": f.description} for f in table.schema]
        schema.table(Table.from_rows(fields, Schema.of(column="string", type="string", nullable="bool", description="string")))
    with report.section("Columns") as columns:
        rows: list[dict[str, Any]] = []
        for s in stats:
            rows.append(
                {
                    "column": s.name,
                    "nulls": s.nulls,
                    "null %": s.null_ratio,
                    "distinct": s.distinct,
                    "min": _short(s.minimum),
                    "max": _short(s.maximum),
                    "mean": s.mean,
                    "stddev": s.stddev,
                    "top values": ", ".join(f"{_short(v, 20)} ({c})" for v, c in s.top),
                }
            )
        stats_schema = Schema(
            [Field("column", DataType.STRING), Field("nulls", DataType.INT), Field("null %", DataType.FLOAT), Field("distinct", DataType.INT),
             Field("min", DataType.STRING), Field("max", DataType.STRING), Field("mean", DataType.FLOAT), Field("stddev", DataType.FLOAT),
             Field("top values", DataType.STRING)]
        )
        columns.table(Table(stats_schema, rows), formats={"null %": "percent", "mean": "significant:4", "stddev": "significant:4"})
        unique = [s.name for s in stats if s.unique and table.num_rows > 1]
        if unique:
            columns.paragraph("Unique columns: " + ", ".join(code(n) for n in unique) + ".")
        numeric = [s for s in stats if s.mean is not None and s.distinct > 1][: max(charts, 0)]
        for s in numeric:
            columns.chart(histogram_chart(table.column(s.name), name=s.name, title=f"Distribution of {s.name}"))
    if sample_rows > 0 and table.num_rows:
        with report.section("Sample rows") as sample:
            sample.table(table, max_rows=sample_rows)
    return report


def _short(value: Any, limit: int = 32) -> str:
    text = format_value(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _status_ok(status: Any) -> bool:
    return str(status).lower() in _OK_STATUSES


def run_summary(run: Mapping[str, Any], *, title: str | None = None) -> Report:
    """Overview of one pipeline run: timing, per-step status and row counts, failures."""
    _require(run, ("run_id", "pipeline", "status", "steps"), "run")
    steps = run["steps"]
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)):
        raise ConfigError("run['steps'] must be a list of step mappings")
    for index, step in enumerate(steps):
        _require(step, ("name", "status"), f"run['steps'][{index}]")
    started = run.get("started_at")
    finished = run.get("finished_at")
    elapsed = None
    if not is_null(started) and not is_null(finished):
        elapsed = to_datetime(finished) - to_datetime(started)
    report = Report(title or f"Run {run['run_id']}", metadata={"pipeline": run["pipeline"], "run_id": run["run_id"]})
    failed = [s for s in steps if not _status_ok(s["status"]) and str(s["status"]).lower() != "skipped"]
    rows_out = [s.get("rows_out") for s in steps if not is_null(s.get("rows_out"))]
    report.key_values(
        [
            ("Status", run["status"]),
            ("Started", to_datetime(started) if not is_null(started) else "—"),
            ("Finished", to_datetime(finished) if not is_null(finished) else "—"),
            ("Duration", format_duration(elapsed) if elapsed is not None else "—"),
            ("Steps", f"{len(steps)} ({len(failed)} failed)" if failed else len(steps)),
            ("Rows written", format_integer(rows_out[-1]) if rows_out else "—"),
        ]
    )
    if _status_ok(run["status"]) and not failed:
        report.callout(f"All {_plural(len(steps), 'step')} finished successfully.", "success")
    else:
        lines = [f"{code(s['name'])}: {escape_inline(s.get('error') or s['status'])}" for s in failed]
        report.callout(f"Run {escape_inline(str(run['status']))}; {_plural(len(failed), 'step')} did not succeed.", "error", title="Run failed")
        if lines:
            report.bullets(lines)
    rows = []
    durations = []
    for step in steps:
        duration = step.get("duration")
        seconds = to_timedelta(duration).total_seconds() if not is_null(duration) else None
        rows_in, rows_out_step = step.get("rows_in"), step.get("rows_out")
        delta = rows_out_step - rows_in if not (is_null(rows_in) or is_null(rows_out_step)) else None
        rows.append({"step": step["name"], "status": step["status"], "duration": seconds, "rows in": rows_in, "rows out": rows_out_step, "Δ rows": delta, "error": step.get("error") or ""})
        durations.append(seconds)
    schema = Schema.of(step="string", status="string", duration="float", **{"rows in": "int", "rows out": "int", "Δ rows": "int"}, error="string")
    with report.section("Steps") as section:
        section.table(Table(schema, rows), formats={"duration": "duration", "Δ rows": "delta", "error": {"max_width": 50}})
        timed = [(s["name"], d) for s, d in zip(steps, durations) if d is not None]
        if len(timed) >= 2:
            section.chart(bar_chart([n for n, _ in timed], [d for _, d in timed], horizontal=True, title="Step durations", value_format="duration"))
    return report


def validation_summary(result: Mapping[str, Any], *, title: str = "Validation results") -> Report:
    """Pass/fail overview of validation rule results, failures first by severity."""
    _require(result, ("passed", "results"), "validation result")
    results = list(result["results"])
    for index, item in enumerate(results):
        _require(item, ("rule", "passed"), f"results[{index}]")
    failures = [r for r in results if not r["passed"]]
    report = Report(title)
    by_severity: dict[str, int] = {}
    for item in failures:
        severity = str(item.get("severity") or "error").lower()
        by_severity[severity] = by_severity.get(severity, 0) + 1
    pairs: list[tuple[str, Any]] = [("Overall", "passed" if result["passed"] else "failed"), ("Rules", len(results)), ("Passed", len(results) - len(failures))]
    pairs.extend((f"Failed ({severity})", count) for severity, count in sorted(by_severity.items(), key=lambda kv: SEVERITY_RANK.get(kv[0], 9)))
    report.key_values(pairs)
    if not failures:
        report.callout(f"All {_plural(len(results), 'rule')} passed.", "success")
    else:
        level = "error" if not result["passed"] else "warning"
        report.callout(f"{format_integer(len(failures))} of {_plural(len(results), 'rule')} failed.", level)
    ordered = sorted(results, key=lambda r: (bool(r["passed"]), SEVERITY_RANK.get(str(r.get("severity") or "error").lower(), 9)))
    rows = [
        {
            "status": "pass" if r["passed"] else "FAIL",
            "rule": str(r["rule"]),
            "severity": str(r.get("severity") or ""),
            "failing rows": r.get("failing_rows"),
            "message": r.get("message") or "",
        }
        for r in ordered
    ]
    schema = Schema.of(status="string", rule="string", severity="string", **{"failing rows": "int"}, message="string")
    report.table(Table(schema, rows), title="Rules", formats={"message": {"max_width": 60}})
    counted = [(str(r["rule"]), r.get("failing_rows")) for r in failures if not is_null(r.get("failing_rows"))]
    if len(counted) >= 2:
        report.chart(bar_chart([n for n, _ in counted], [c for _, c in counted], horizontal=True, title="Failing rows per rule"))
    elif len(counted) == 1:
        report.paragraph(f"{code(counted[0][0])} failed on {format_number(counted[0][1])} rows.")
    return report
