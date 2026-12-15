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


@dataclasses.dataclass(frozen=True)
class ContractChange:
    """One difference between two contract versions."""

    kind: str
    target: str
    message: str
    breaking: bool
    before: Any = None
    after: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "message": self.message,
            "breaking": self.breaking,
            "before": jsonable(self.before),
            "after": jsonable(self.after),
        }


@dataclasses.dataclass
class ContractDiff:
    """All changes from ``old`` to ``new``, most important first."""

    dataset: str
    old_version: str
    new_version: str
    changes: list[ContractChange]

    @property
    def breaking(self) -> bool:
        return any(change.breaking for change in self.changes)

    @property
    def breaking_changes(self) -> list[ContractChange]:
        return [change for change in self.changes if change.breaking]

    def is_empty(self) -> bool:
        return not self.changes

    def suggested_bump(self) -> str:
        """``"major"`` for breaking changes, ``"minor"`` for additions, ``"patch"`` for metadata, else ``"none"``."""
        if not self.changes:
            return "none"
        if self.breaking:
            return "major"
        if any(c.kind in ("column_added", "constraint_added", "rule_added", "sla_changed", "constraint_changed",
                          "rule_changed", "schema_mode_changed") for c in self.changes):
            return "minor"
        return "patch"

    def version_problems(self) -> list[str]:
        """Explain why the new version number does not match the changes (empty if it does)."""
        try:
            old, new = parse_version(self.old_version), parse_version(self.new_version)
        except ConfigError as exc:
            return [exc.message]
        bump = self.suggested_bump()
        problems = []
        if bump != "none" and new <= old:
            problems.append(f"version {self.new_version} is not newer than {self.old_version} although the contract changed")
        elif bump == "major" and new[0] <= old[0]:
            problems.append(f"breaking changes require a major version above {old[0]}, got {self.new_version}")
        elif bump == "minor" and new[:2] <= old[:2]:
            problems.append(f"added guarantees require at least a minor version bump from {self.old_version}")
        return problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset,
            "old_version": self.old_version,
            "new_version": self.new_version,
            "breaking": self.breaking,
            "suggested_bump": self.suggested_bump(),
            "version_problems": self.version_problems(),
            "changes": [change.to_dict() for change in self.changes],
        }

    def to_text(self) -> str:
        header = f"contract {self.dataset!r}: {self.old_version} -> {self.new_version}"
        if not self.changes:
            return header + "\n  no changes"
        lines = [header + f" ({len(self.changes)} change(s), suggested bump: {self.suggested_bump()})"]
        for change in self.changes:
            marker = "!" if change.breaking else "+" if change.kind.endswith("_added") else "~"
            lines.append(f"  {marker} {change.message}")
        for problem in self.version_problems():
            lines.append(f"  version: {problem}")
        return "\n".join(lines)


def diff_contracts(old: Contract, new: Contract) -> ContractDiff:
    """Compute the :class:`ContractDiff` from ``old`` to ``new``."""
    if old.dataset != new.dataset:
        raise ConfigError(f"cannot diff contracts of different datasets: {old.dataset!r} and {new.dataset!r}")
    changes: list[ContractChange] = []
    changes.extend(_schema_changes(old, new))
    changes.extend(_constraint_changes(old, new))
    changes.extend(_rule_changes(old, new))
    changes.extend(_sla_changes(old, new))
    if old.owner != new.owner:
        changes.append(ContractChange("owner_changed", "owner", f"owner changed from {old.owner!r} to {new.owner!r}",
                                      False, old.owner, new.owner))
    if old.description != new.description:
        changes.append(ContractChange("description_changed", "description", "description changed", False))
    changes.sort(key=lambda c: (_KIND_ORDER.index(c.kind), c.target))
    return ContractDiff(old.dataset, old.version, new.version, changes)


def _schema_changes(old: Contract, new: Contract) -> list[ContractChange]:
    changes = []
    for field in old.schema:
        after = new.schema.get(field.name)
        if after is None:
            changes.append(ContractChange("column_removed", field.name, f"column {field.name!r} removed", True,
                                          str(field), None))
            continue
        if field.dtype is not after.dtype:
            breaking = not _is_safe_type_change(field.dtype, after.dtype)
            changes.append(ContractChange(
                "type_changed", field.name,
                f"column {field.name!r} type changed from {field.dtype.value} to {after.dtype.value}",
                breaking, field.dtype.value, after.dtype.value,
            ))
        if field.nullable != after.nullable:
            loosened = after.nullable
            changes.append(ContractChange(
                "nullability_changed", field.name,
                f"column {field.name!r} became {'nullable' if loosened else 'required'}",
                loosened, field.nullable, after.nullable,
            ))
    for field in new.schema:
        if field.name not in old.schema:
            changes.append(ContractChange("column_added", field.name, f"column {field.name!r} added ({field.dtype.value})",
                                          False, None, str(field)))
    if old.strict_schema != new.strict_schema:
        changes.append(ContractChange(
            "schema_mode_changed", "schema",
            f"schema mode changed to {'strict' if new.strict_schema else 'lenient'}",
            False, old.strict_schema, new.strict_schema,
        ))
    return changes
