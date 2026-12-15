"""Data contracts: a versioned agreement about a dataset's shape and quality.

A contract names a dataset, its owner and version, the expected
:class:`Schema`, per-column constraints, additional rules and a service level
(freshness and volume).  It is usually kept next to the pipeline as TOML::

    dataset = "orders"
    version = "1.2.0"
    owner = "sales-data"

    [schema]
    strict = true

    [[fields]]
    name = "order_id"
    type = "int"
    nullable = false
    unique = true

    [[fields]]
    name = "status"
    type = "string"
    allowed = ["open", "shipped", "cancelled"]

    [sla]
    freshness = "1d"
    freshness_column = "updated_at"
    min_rows = 1

    [[rules]]
    type = "expression"
    expression = "total >= 0"

and checked with ``Contract.load("orders.contract.toml").validate(table)``.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import math
import os
import re
from typing import Any, Mapping, Sequence

from ..core.config import load_file, loads
from ..core.errors import ConfigError, PipewrightError, SchemaError
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import format_duration
from .report import ValidationReport
from .rule import Rule, Severity, build_rule
from .suite import Suite
from .validator import Validator
from .values import jsonable, parse_duration_option

_FIELD_KEYS = frozenset({"name", "type", "dtype", "nullable", "description", "metadata"})
#: Column constraint shorthands accepted in field definitions and the options they map to.
_CONSTRAINT_KEYS = frozenset({
    "required", "unique", "min", "max", "allowed", "enum", "pattern", "min_length", "max_length",
    "severity", "checks", "exclusive_min", "exclusive_max",
})
_VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?([-+].*)?$")


@dataclasses.dataclass
class ServiceLevel:
    """Freshness and volume guarantees of a dataset."""

    freshness: _dt.timedelta | None = None
    freshness_column: str | None = None
    min_rows: int | None = None
    max_rows: int | None = None
    severity: Severity = Severity.ERROR

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "ServiceLevel":
        if not data:
            return cls()
        unknown = sorted(set(data) - {"freshness", "freshness_column", "min_rows", "max_rows", "severity"})
        if unknown:
            raise ConfigError(f"contract sla has unknown key(s): {', '.join(unknown)}", details={"unknown": unknown})
        freshness = data.get("freshness")
        level = cls(
            freshness=None if freshness is None else parse_duration_option(freshness, "sla.freshness"),
            freshness_column=data.get("freshness_column"),
            min_rows=_optional_count(data.get("min_rows"), "sla.min_rows"),
            max_rows=_optional_count(data.get("max_rows"), "sla.max_rows"),
            severity=Severity.parse(data.get("severity", "error")),
        )
        if level.freshness is not None and not level.freshness_column:
            raise ConfigError("contract sla.freshness requires sla.freshness_column")
        if level.min_rows is not None and level.max_rows is not None and level.min_rows > level.max_rows:
            raise ConfigError("contract sla.min_rows is greater than sla.max_rows")
        return level

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.freshness is not None:
            data["freshness"] = format_duration(self.freshness)
            data["freshness_column"] = self.freshness_column
        if self.min_rows is not None:
            data["min_rows"] = self.min_rows
        if self.max_rows is not None:
            data["max_rows"] = self.max_rows
        if data and self.severity is not Severity.ERROR:
            data["severity"] = self.severity.value
        return data

    def is_empty(self) -> bool:
        return self.freshness is None and self.min_rows is None and self.max_rows is None

    def rules(self, *, clock: Any = None) -> list[Rule]:
        """Rules enforcing the service level."""
        rules: list[Rule] = []
        common = {"severity": self.severity, "tags": ("sla",)}
        if self.freshness is not None and self.freshness_column:
            rules.append(build_rule({"type": "freshness", "column": self.freshness_column, "max_age": self.freshness,
                                     "clock": clock, "id": "sla:freshness", **common}))
        if self.min_rows is not None or self.max_rows is not None:
            rules.append(build_rule({"type": "row_count", "min": self.min_rows, "max": self.max_rows,
                                     "id": "sla:row_count", **common}))
        return rules


@dataclasses.dataclass
class Contract:
    """A dataset contract; see the module documentation for the file format."""

    dataset: str
    schema: Schema
    version: str = "1.0.0"
    owner: str | None = None
    description: str = ""
    strict_schema: bool = False
    constraints: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    rules: list[Rule] = dataclasses.field(default_factory=list)
    sla: ServiceLevel = dataclasses.field(default_factory=ServiceLevel)
    tags: list[str] = dataclasses.field(default_factory=list)
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.dataset, str) or not self.dataset.strip():
            raise ConfigError("contract requires a non-empty 'dataset' name")
        for column in self.constraints:
            if column not in self.schema:
                raise ConfigError(f"contract {self.dataset!r} constrains unknown column {column!r}")

    # -- loading ----------------------------------------------------------
