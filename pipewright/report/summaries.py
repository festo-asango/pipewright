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
