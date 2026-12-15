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
