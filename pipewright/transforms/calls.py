"""Parser for function-call shorthand used by aggregate and window specs.

Accepted forms::

    count(*)
    sum(amount)
    count(distinct user_id)
    percentile(latency, 0.9)
    string_agg(name, '; ')
    sum(price * quantity)
    sum(amount) filter (where status = 'paid')
    lag(`unit price`, 2, 0)

Arguments are split at top-level commas (quotes, back ticks and nested
parentheses are respected).  The first argument is usually a column or an
expression; further arguments are literals.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from ..core.errors import TransformError

_NAME_RE = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FILTER_RE = re.compile(r"^\s*filter\s*\(\s*where\s+(?P<cond>.+)\)\s*$", re.IGNORECASE | re.DOTALL)
_DISTINCT_RE = re.compile(r"^\s*distinct\s+(?P<rest>.+)$", re.IGNORECASE | re.DOTALL)
_NUMBER_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
