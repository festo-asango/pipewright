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


def _is_safe_type_change(before: DataType, after: DataType) -> bool:
    """Narrowing (e.g. ``float`` -> ``int``) keeps every old consumer working; widening does not."""
    return after is not DataType.ANY and common_supertype(before, after) is before and before is not DataType.STRING


def _constraint_changes(old: Contract, new: Contract) -> list[ContractChange]:
    changes = []
    # Constraints of added or removed columns are covered by the column change itself.
    shared = [name for name in old.schema.names if name in new.schema]
    for column in sorted(c for c in set(old.constraints) | set(new.constraints) if c in shared):
        before = old.constraints.get(column, {})
        after = new.constraints.get(column, {})
        for key in sorted(set(before) | set(after)):
            if key == "severity" or before.get(key) == after.get(key):
                continue
            target = f"{column}.{key}"
            if key not in after:
                changes.append(ContractChange("constraint_removed", target, f"constraint {key} removed from {column!r}",
                                              True, before[key], None))
            elif key not in before:
                changes.append(ContractChange("constraint_added", target, f"constraint {key} added to {column!r}",
                                              False, None, after[key]))
            else:
                loosened = _loosened(key, before[key], after[key])
                changes.append(ContractChange(
                    "constraint_changed", target,
                    f"constraint {key} of {column!r} changed from {format_value(before[key])} to {format_value(after[key])}",
                    loosened, before[key], after[key],
                ))
    return changes


def _loosened(key: str, before: Any, after: Any) -> bool:
    """Whether changing a constraint from ``before`` to ``after`` weakens the guarantee."""
    try:
        if key in ("min", "exclusive_min", "min_length"):
            return after < before
        if key in ("max", "exclusive_max", "max_length"):
            return after > before
    except TypeError:
        return True
    if key in ("allowed", "enum"):
        return not set(map(repr, after)) <= set(map(repr, before))
    if key in ("required", "unique"):
        return bool(before) and not bool(after)
    return True


def _rule_changes(old: Contract, new: Contract) -> list[ContractChange]:
    before = {rule.rule_id: rule for rule in old.rules}
    after = {rule.rule_id: rule for rule in new.rules}
    changes = []
    for rule_id, rule in before.items():
        if rule_id not in after:
            changes.append(ContractChange("rule_removed", rule_id, f"rule {rule_id!r} removed", True, rule.to_config(), None))
            continue
        updated = after[rule_id]
        old_config, new_config = rule.to_config(), updated.to_config()
        if old_config != new_config:
            changes.append(ContractChange(
                "rule_changed", rule_id, f"rule {rule_id!r} changed{_rule_change_note(rule, updated)}",
                _rule_loosened(rule, updated, old_config, new_config), old_config, new_config,
            ))
    for rule_id, rule in after.items():
        if rule_id not in before:
            changes.append(ContractChange("rule_added", rule_id, f"rule {rule_id!r} added", False, None, rule.to_config()))
    return changes


def _rule_loosened(old: Rule, new: Rule, old_config: dict[str, Any], new_config: dict[str, Any]) -> bool:
    if new.severity.rank < old.severity.rank or old.type_name != new.type_name:
        return True
    changed = {k for k in set(old_config) | set(new_config) if old_config.get(k) != new_config.get(k)}
    changed.discard("severity")
    changed.discard("description")
    changed.discard("tags")
    if not changed:
        return False
    for key in changed:
        if key not in ("min", "max", "min_ratio", "max_ratio", "values"):
            return True
        if old_config.get(key) is None or new_config.get(key) is None:
            return new_config.get(key) is None
        if key == "values" and new.type_name == "forbidden_values":
            # Forbidding fewer values is the loosening direction here.
            if _loosened("allowed", new_config[key], old_config[key]):
                return True
            continue
        mapped = {"min_ratio": "min", "max_ratio": "max", "values": "allowed"}.get(key, key)
        if _loosened(mapped, old_config[key], new_config[key]):
            return True
    return False


def _rule_change_note(old: Rule, new: Rule) -> str:
    if old.severity is not new.severity:
        direction = "lowered" if new.severity.rank < old.severity.rank else "raised"
        return f" (severity {direction} from {old.severity.value} to {new.severity.value})"
    return ""


def _sla_changes(old: Contract, new: Contract) -> list[ContractChange]:
    a, b = old.sla, new.sla
    changes = []
    if a.freshness != b.freshness or a.freshness_column != b.freshness_column:
        if b.freshness is None:
            loosened = True
        elif a.freshness is None:
            loosened = False
        else:
            loosened = b.freshness > a.freshness or a.freshness_column != b.freshness_column
        before, after = a.to_dict().get("freshness"), b.to_dict().get("freshness")
        changes.append(ContractChange("sla_changed", "sla.freshness",
                                      f"freshness SLA changed from {before or 'none'} to {after or 'none'}",
                                      loosened, before, after))
    for key, looser in (("min_rows", lambda x, y: y is None or (x is not None and y < x)),
                        ("max_rows", lambda x, y: y is None or (x is not None and y > x))):
        x, y = getattr(a, key), getattr(b, key)
        if x != y:
            changes.append(ContractChange("sla_changed", f"sla.{key}", f"SLA {key} changed from {x} to {y}",
                                          looser(x, y), x, y))
    if a.severity is not b.severity and not b.is_empty():
        changes.append(ContractChange("sla_changed", "sla.severity", f"SLA severity changed to {b.severity.value}",
                                      b.severity.rank < a.severity.rank, a.severity.value, b.severity.value))
    return changes


def is_compatible(old: Contract, new: Contract) -> bool:
    """True if ``new`` introduces no breaking change relative to ``old``."""
    return not diff_contracts(old, new).breaking

