"""Statistical rules: a column aggregate or the null ratio must lie within bounds.

Aggregates are computed with :mod:`pipewright.core.aggregates`, so any
registered aggregate name works as ``stat``::

    {"type": "statistic", "column": "amount", "stat": "median", "min": 10, "max": 50}
    {"type": "mean", "column": "score", "min": 0.4, "max": 0.6}
    {"type": "stddev", "column": "latency", "max": 120}
    {"type": "null_ratio", "column": "email", "max_ratio": 0.1}
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from ..core.aggregates import make_accumulator
from ..core.errors import ConfigError, NotFoundError
from ..core.registry import AGGREGATES
from ..core.table import Table
from ..core.types import is_null
from .ratio_rules import RatioRule
from .rule import CheckResult, Rule, register_rule
from .values import as_float, check_number_option, format_value, resolve_columns

_NUMERIC_STATS = frozenset({"sum", "avg", "mean", "average", "variance", "var", "var_samp", "var_pop", "stddev",
                            "std", "stddev_samp", "stddev_pop", "median", "percentile", "quantile", "product"})
