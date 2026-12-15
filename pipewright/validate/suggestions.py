"""Suggest a starter suite from a :class:`TableProfile`.

The heuristics are deliberately conservative and every suggestion carries a
reason and a confidence so a person can review them before adopting::

    profile = profile_table(table)
    for item in suggest(profile):
        print(f"{item.confidence:.0%}  {item.rule.rule_id}: {item.reason}")
    suite = suggest_rules(profile)
    Path("checks.json").write_text(json.dumps(suite.to_config(), indent=2))

Suggested rules: ``row_count`` (non-empty table), ``not_null`` for complete
columns, ``completeness`` for nearly complete ones, ``unique`` for key-like
columns, ``range`` from observed extremes, ``allowed_values`` for
low-cardinality strings, ``regex`` for strings sharing one shape and ``type``
for strings that consistently parse as another type.
"""

from __future__ import annotations

import dataclasses
import math
import re
from typing import Any, Mapping

from ..core.errors import ConfigError
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType
from .contract import Contract
from .patterns import pattern_to_regex
from .profile import ColumnProfile, ProfileOptions, TableProfile, profile_table
from .rule import Rule, Severity, build_rule
from .suite import Suite

_KEY_NAME = re.compile(r"(^|_)(id|key|uuid|guid|code|number|no)$", re.IGNORECASE)
_NUMERIC_TYPES = ("int", "float", "decimal")
_TEMPORAL_TYPES = ("date", "datetime")


@dataclasses.dataclass
class SuggestOptions:
    """Thresholds steering :func:`suggest`."""

    severity: str = "error"
    soft_severity: str = "warning"
    min_rows: int = 10
    range_margin: float = 0.0
    completeness_floor: float = 0.9
    max_allowed_values: int = 12
    max_category_ratio: float = 0.2
    pattern_share: float = 0.98
    include_ranges: bool = True
    include_patterns: bool = True
    include_types: bool = True
    include_row_count: bool = True

    def __post_init__(self) -> None:
        self.severity = Severity.parse(self.severity).value
        self.soft_severity = Severity.parse(self.soft_severity).value
        for option in ("range_margin", "completeness_floor", "max_category_ratio", "pattern_share"):
            value = getattr(self, option)
            if not isinstance(value, (int, float)) or value < 0 or (option != "range_margin" and value > 1):
                raise ConfigError(f"suggest option {option!r} is out of range: {value!r}")

    @classmethod
    def from_mapping(cls, value: "SuggestOptions | Mapping[str, Any] | None") -> "SuggestOptions":
        if value is None:
            return cls()
        if isinstance(value, SuggestOptions):
            return value
        known = {f.name for f in dataclasses.fields(cls)}
        unknown = sorted(set(value) - known)
        if unknown:
            raise ConfigError(f"unknown suggest option(s): {', '.join(unknown)}", details={"allowed": sorted(known)})
        return cls(**dict(value))
