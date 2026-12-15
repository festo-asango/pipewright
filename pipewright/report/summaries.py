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
