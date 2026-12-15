"""Suites: ordered, uniquely identified collections of rules.

A suite can be assembled in Python, from a list of rule configurations, or
from a TOML/JSON file::

    suite = Suite([NotNullRule("id"), {"type": "unique", "column": "id"}], name="orders")
    suite = Suite.from_config({"name": "orders", "rules": [{"type": "not_null", "column": "id"}]})
    suite = Suite.from_file("checks/orders.toml")

Rules without an explicit ``id`` get one derived from their type and
columns; when two rules would share an id the later one is suffixed with
``#2``, ``#3``...  Explicit duplicate ids are rejected.
"""

from __future__ import annotations

import copy
import os
from typing import Any, Iterable, Iterator, Mapping, Sequence

from ..core.config import load_file
from ..core.errors import ConfigError, NotFoundError
from .rule import Rule, Severity, build_rule

RuleLike = Rule | Mapping[str, Any]


class Suite:
    """An ordered collection of rules with unique ids."""

    def __init__(
        self,
        rules: Iterable[RuleLike] = (),
        *,
        name: str = "suite",
        description: str = "",
        defaults: Mapping[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.description = description
        #: Options merged into every rule configuration added later (e.g. a default severity).
        self.defaults: dict[str, Any] = dict(defaults or {})
        self._rules: list[Rule] = []
        self._ids: dict[str, Rule] = {}
        for position, rule in enumerate(rules):
            try:
                self.add(rule)
            except ConfigError as exc:
                raise exc.with_details(position=position, suite=name)

    # -- construction -----------------------------------------------------

    @classmethod
    def from_config(cls, config: Mapping[str, Any] | Sequence[RuleLike], *, name: str | None = None) -> "Suite":
        """Build a suite from ``{"name", "description", "defaults", "rules"}`` or a bare rule list."""
        if isinstance(config, Mapping):
            unknown = sorted(set(config) - {"name", "description", "defaults", "rules"})
            if unknown:
                raise ConfigError(f"suite configuration has unknown key(s): {', '.join(unknown)}", details={"unknown": unknown})
            rules = config.get("rules", [])
            if not isinstance(rules, (list, tuple)):
                raise ConfigError("suite 'rules' must be a list of rule configurations")
            defaults = config.get("defaults") or {}
            if not isinstance(defaults, Mapping):
                raise ConfigError("suite 'defaults' must be a table of rule options")
            return cls(
                rules,
                name=name or str(config.get("name", "suite")),
                description=str(config.get("description", "")),
                defaults=defaults,
            )
        if isinstance(config, (str, bytes)) or not isinstance(config, Sequence):
            raise ConfigError(f"suite configuration must be a mapping or a list, got {type(config).__name__}")
        return cls(config, name=name or "suite")

    @classmethod
    def from_file(cls, path: str | os.PathLike[str]) -> "Suite":
        """Load a suite from a TOML or JSON file.

        The file holds a suite mapping; in TOML rules are written as an array
        of tables (``[[rules]]``).
        """
        data = load_file(path)
        if "suite" in data and isinstance(data["suite"], Mapping):
            data = data["suite"]
        suite = cls.from_config(data, name=data.get("name") or os.path.splitext(os.path.basename(os.fspath(path)))[0])
        return suite

    # -- mutation -----------------------------------------------------------

    def add(self, rule: RuleLike) -> Rule:
        """Append a rule (or rule configuration) and return the stored rule."""
        if isinstance(rule, Mapping):
            config = dict(self.defaults)
            config.update(rule)
            rule = build_rule(config)
        elif not isinstance(rule, Rule):
            raise ConfigError(f"suite entries must be rules or rule configurations, got {type(rule).__name__}")
        rule_id = rule.rule_id
        if rule_id in self._ids:
            if rule.id:
                raise ConfigError(f"duplicate rule id {rule_id!r} in suite {self.name!r}", details={"rule_id": rule_id})
            counter = 2
            while f"{rule_id}#{counter}" in self._ids:
                counter += 1
            rule = copy.copy(rule)
            rule.id = f"{rule_id}#{counter}"
            rule_id = rule.id
        self._rules.append(rule)
        self._ids[rule_id] = rule
        return rule

    def extend(self, rules: Iterable[RuleLike]) -> "Suite":
        for rule in rules:
            self.add(rule)
        return self

    def remove(self, rule_id: str) -> Rule:
        """Remove and return the rule with ``rule_id``."""
        rule = self.get(rule_id)
        self._rules.remove(rule)
        del self._ids[rule_id]
        return rule

    # -- access -------------------------------------------------------------

    def get(self, rule_id: str) -> Rule:
        try:
            return self._ids[rule_id]
        except KeyError:
            raise NotFoundError("rule", rule_id, self._ids) from None

    def __contains__(self, item: object) -> bool:
        if isinstance(item, Rule):
            return item in self._rules
        return item in self._ids

    def __iter__(self) -> Iterator[Rule]:
        return iter(list(self._rules))

    def __len__(self) -> int:
        return len(self._rules)

    def __bool__(self) -> bool:
        return bool(self._rules)

    def __repr__(self) -> str:
        return f"<Suite {self.name!r}: {len(self._rules)} rules>"

    @property
    def rules(self) -> list[Rule]:
        return list(self._rules)

    @property
    def ids(self) -> list[str]:
        return [rule.rule_id for rule in self._rules]

    def required_columns(self) -> set[str]:
        """Union of the columns every rule needs."""
        needed: set[str] = set()
        for rule in self._rules:
            needed |= rule.required_columns()
        return needed

    def columns(self) -> list[str]:
        """Columns referenced by column-scoped rules, in first-seen order."""
        seen: dict[str, None] = {}
        for rule in self._rules:
            for name in rule.columns:
                seen.setdefault(name, None)
        return list(seen)

    def rules_for(self, column: str) -> list[Rule]:
        return [rule for rule in self._rules if column in rule.columns]

    # -- derivation ---------------------------------------------------------

    def select(
        self,
        *,
        tags: Iterable[str] | None = None,
        min_severity: Severity | str | None = None,
        columns: Iterable[str] | None = None,
        types: Iterable[str] | None = None,
        exclude: Iterable[str] = (),
    ) -> "Suite":
        """Sub-suite of the rules matching every given criterion.

        ``tags`` keeps rules carrying at least one of the tags, ``columns``
        rules touching at least one of the columns, ``types`` rules of the
        given types and ``exclude`` drops rule ids.
        """
        tag_set = set(tags) if tags is not None else None
        column_set = set(columns) if columns is not None else None
        type_set = set(types) if types is not None else None
        excluded = set(exclude)
        threshold = Severity.parse(min_severity) if min_severity is not None else None
        chosen = []
        for rule in self._rules:
            if rule.rule_id in excluded:
                continue
            if tag_set is not None and not tag_set.intersection(rule.tags):
                continue
            if column_set is not None and not column_set.intersection(rule.columns):
                continue
            if type_set is not None and rule.type_name not in type_set:
                continue
            if threshold is not None and not rule.severity.at_least(threshold):
                continue
            chosen.append(rule)
        suite = Suite(name=self.name, description=self.description, defaults=self.defaults)
        for rule in chosen:
            suite._rules.append(rule)
            suite._ids[rule.rule_id] = rule
        return suite

    def merge(self, other: "Suite | Iterable[RuleLike]", *, name: str | None = None) -> "Suite":
        """New suite with this suite's rules followed by ``other``'s."""
        merged = Suite(self._rules, name=name or self.name, description=self.description, defaults=self.defaults)
        merged.extend(other)
        return merged

    def __add__(self, other: "Suite") -> "Suite":
        if not isinstance(other, Suite):
            return NotImplemented
        return self.merge(other)

    def with_severity(self, severity: Severity | str) -> "Suite":
        """Copy of the suite with every rule's severity replaced."""
        level = Severity.parse(severity)
        rules = []
        for rule in self._rules:
            clone = copy.copy(rule)
            clone.severity = level
            rules.append(clone)
        return Suite(rules, name=self.name, description=self.description, defaults=self.defaults)

    def to_config(self) -> dict[str, Any]:
        """Configuration mapping accepted by :meth:`from_config`."""
        config: dict[str, Any] = {"name": self.name}
        if self.description:
            config["description"] = self.description
        if self.defaults:
            config["defaults"] = dict(self.defaults)
        config["rules"] = [rule.to_config() for rule in self._rules]
        return config

    def describe(self) -> str:
        """Multi-line listing: one line per rule with severity and description."""
        if not self._rules:
            return f"suite {self.name!r} (no rules)"
        width = max(len(rule.rule_id) for rule in self._rules)
        lines = [f"suite {self.name!r} ({len(self._rules)} rules)"]
        for rule in self._rules:
            note = f"  {rule.description}" if rule.description else ""
            lines.append(f"  {rule.rule_id.ljust(width)}  [{rule.severity.value}]{note}")
        return "\n".join(lines)


def as_suite(rules: "Suite | Iterable[RuleLike] | Mapping[str, Any] | None", *, name: str = "suite") -> Suite:
    """Coerce a suite, a rule list or a suite configuration into a :class:`Suite`."""
    if isinstance(rules, Suite):
        return rules
    if rules is None:
        return Suite(name=name)
    if isinstance(rules, Rule):
        return Suite([rules], name=name)
    if isinstance(rules, Mapping):
        if "type" in rules or "rule" in rules:
            return Suite([rules], name=name)
        return Suite.from_config(rules, name=rules.get("name", name))
    return Suite.from_config(list(rules), name=name)
