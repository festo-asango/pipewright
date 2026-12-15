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
