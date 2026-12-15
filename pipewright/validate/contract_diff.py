"""Compare two versions of a data contract.

Changes are judged from the consumer's point of view: anything that removes
or loosens a guarantee (a dropped column, a column becoming nullable, a
removed rule, a slower freshness SLA) is *breaking*; tightening or adding
guarantees is not.  :meth:`ContractDiff.suggested_bump` turns the verdict
into a semantic version bump and :meth:`ContractDiff.version_problems` checks
that the new contract's version actually reflects it.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from ..core.errors import ConfigError
from ..core.types import DataType, common_supertype
from .contract import Contract, parse_version
from .rule import Rule
from .values import format_value, jsonable

_KIND_ORDER = (
    "column_removed", "type_changed", "nullability_changed", "constraint_removed", "constraint_changed",
    "rule_removed", "rule_changed", "sla_changed", "schema_mode_changed", "column_added", "constraint_added",
    "rule_added", "owner_changed", "description_changed",
)
