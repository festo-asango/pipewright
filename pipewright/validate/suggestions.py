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


@dataclasses.dataclass
class Suggestion:
    """A proposed rule with the evidence behind it."""

    rule: Rule
    reason: str
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {"rule": self.rule.to_config(), "reason": self.reason, "confidence": round(self.confidence, 3)}


def suggest(profile: TableProfile, options: SuggestOptions | Mapping[str, Any] | None = None) -> list[Suggestion]:
    """All suggestions for ``profile``, table rules first, then column by column."""
    opts = SuggestOptions.from_mapping(options)
    found: list[Suggestion] = []
    if opts.include_row_count and profile.row_count > 0:
        found.append(_make({"type": "row_count", "min": 1, "severity": opts.severity},
                           f"the profiled table had {profile.row_count} rows", 0.9))
    for column in profile:
        found.extend(_column_suggestions(column, opts))
    return found


def suggest_rules(
    profile: TableProfile,
    options: SuggestOptions | Mapping[str, Any] | None = None,
    *,
    name: str | None = None,
    min_confidence: float = 0.0,
) -> Suite:
    """Suite of the suggestions with at least ``min_confidence``."""
    suite = Suite(name=name or f"suggested:{profile.name or 'table'}",
                  description="rules suggested from a data profile")
    for item in suggest(profile, options):
        if item.confidence >= min_confidence:
            suite.add(item.rule)
    return suite


def suggest_for_table(
    table: Table,
    options: SuggestOptions | Mapping[str, Any] | None = None,
    *,
    profile_options: ProfileOptions | Mapping[str, Any] | None = None,
    name: str | None = None,
) -> Suite:
    """Profile ``table`` and return the suggested suite."""
    profile_opts = ProfileOptions.from_mapping(profile_options)
    if profile_opts.top_k < 50:
        profile_opts = dataclasses.replace(profile_opts, top_k=50)
    return suggest_rules(profile_table(table, profile_opts, name=name), options, name=name)


def draft_contract(
    profile: TableProfile,
    dataset: str,
    options: SuggestOptions | Mapping[str, Any] | None = None,
    *,
    owner: str | None = None,
    version: str = "0.1.0",
    min_confidence: float = 0.5,
) -> Contract:
    """Draft a data contract from a profile.

    Column-level suggestions become field constraints (``nullable = false``,
    ``unique``, ``min``/``max``, ``allowed``, ``pattern``, lengths); other
    suggestions (row count, completeness, type checks) become contract rules.
    The draft is meant to be reviewed and saved with :meth:`Contract.save`.
    """
    opts = SuggestOptions.from_mapping(options)
    nullable = {column.name: column.nulls > 0 or column.count == 0 for column in profile}
    constraints: dict[str, dict[str, Any]] = {}
    rules: list[Rule] = []
    for item in suggest(profile, opts):
        if item.confidence < min_confidence:
            continue
        config = item.rule.to_config()
        column = config.get("column")
        spec = constraints.setdefault(column, {}) if column else {}
        kind = config["type"]
        if kind == "not_null" and column:
            nullable[column] = False
        elif kind == "unique" and column:
            spec["unique"] = True
        elif kind == "range" and column:
            spec.update({k: config[k] for k in ("min", "max") if k in config})
        elif kind == "allowed_values" and column:
            spec["allowed"] = config["values"]
        elif kind == "regex" and column:
            spec["pattern"] = config["pattern"]
        elif kind == "length" and column:
            spec.update({"min_length": config.get("min"), "max_length": config.get("max")})
        else:
            rules.append(item.rule)
    fields = [
        Field(column.name, DataType.parse(column.dtype), nullable=nullable[column.name])
        for column in profile
    ]
    return Contract(
        dataset=dataset,
        schema=Schema(fields),
        version=version,
        owner=owner,
        description=f"drafted from a profile of {profile.row_count} rows",
        constraints={name: spec for name, spec in constraints.items() if spec},
        rules=rules,
    )
