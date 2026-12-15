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

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, origin: str = "<dict>") -> "Contract":
        """Build a contract from a parsed TOML/JSON document."""
        if "contract" in data and isinstance(data["contract"], Mapping):
            data = data["contract"]
        known = {"dataset", "version", "owner", "description", "schema", "fields", "rules", "sla", "tags", "metadata"}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ConfigError(f"contract in {origin} has unknown key(s): {', '.join(unknown)}",
                              details={"origin": origin, "unknown": unknown})
        dataset = data.get("dataset")
        if not dataset:
            raise ConfigError(f"contract in {origin} requires 'dataset'", details={"origin": origin})
        schema_section = data.get("schema", {})
        if isinstance(schema_section, (list, tuple)):
            schema_section = {"fields": schema_section}
        if not isinstance(schema_section, Mapping):
            raise ConfigError(f"contract 'schema' in {origin} must be a table or a list of fields")
        field_defs = list(data.get("fields", [])) + list(schema_section.get("fields", []))
        if not field_defs:
            raise ConfigError(f"contract {dataset!r} in {origin} declares no fields", details={"origin": origin})
        fields, constraints = _parse_fields(field_defs, dataset)
        try:
            rules = [build_rule(r) for r in data.get("rules", [])]
        except ConfigError as exc:
            raise exc.with_details(contract=dataset, origin=origin)
        return cls(
            dataset=str(dataset),
            schema=Schema(fields),
            version=str(data.get("version", "1.0.0")),
            owner=data.get("owner"),
            description=str(data.get("description", "")),
            strict_schema=bool(schema_section.get("strict", False)),
            constraints=constraints,
            rules=rules,
            sla=ServiceLevel.from_dict(data.get("sla")),
            tags=[str(t) for t in data.get("tags", [])],
            metadata=dict(data.get("metadata", {})),
        )

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "Contract":
        """Read a contract from a ``.toml`` or ``.json`` file."""
        return cls.from_dict(load_file(path), origin=os.fspath(path))

    @classmethod
    def loads(cls, text: str, *, fmt: str = "toml") -> "Contract":
        return cls.from_dict(loads(text, fmt=fmt, origin=f"<{fmt} string>"), origin=f"<{fmt} string>")

    # -- derived views ------------------------------------------------------

    @property
    def version_tuple(self) -> tuple[int, int, int]:
        return parse_version(self.version)

    def field_rules(self) -> list[Rule]:
        """Rules implied by non-nullable fields and per-field constraints."""
        rules: list[Rule] = []
        for field in self.schema:
            spec = self.constraints.get(field.name, {})
            severity = spec.get("severity", "error")
            base = {"column": field.name, "severity": severity, "tags": ["contract"]}
            if not field.nullable or spec.get("required"):
                rules.append(build_rule({"type": "not_null", **base}))
            if spec.get("unique"):
                rules.append(build_rule({"type": "unique", **base}))
            low, high = spec.get("min", spec.get("exclusive_min")), spec.get("max", spec.get("exclusive_max"))
            if low is not None or high is not None:
                inclusive = {(False, False): "both", (True, False): "max", (False, True): "min", (True, True): "neither"}[
                    ("exclusive_min" in spec, "exclusive_max" in spec)
                ]
                rules.append(build_rule({"type": "range", "min": low, "max": high, "inclusive": inclusive, **base}))
            allowed = spec.get("allowed", spec.get("enum"))
            if allowed is not None:
                rules.append(build_rule({"type": "allowed_values", "values": allowed, **base}))
            if spec.get("pattern"):
                rules.append(build_rule({"type": "regex", "pattern": spec["pattern"], **base}))
            if spec.get("min_length") is not None or spec.get("max_length") is not None:
                rules.append(build_rule({"type": "length", "min": spec.get("min_length"),
                                         "max": spec.get("max_length"), **base}))
            for extra in spec.get("checks", []):
                rules.append(build_rule({**base, **extra}))
        return rules

    def suite(self, *, include_schema: bool = True, clock: Any = None) -> Suite:
        """All checks of the contract as one suite: schema, fields, rules, then SLA."""
        suite = Suite(name=f"contract:{self.dataset}", description=self.description)
        if include_schema:
            suite.add(build_rule({
                "type": "schema", "schema": self.schema, "strict": self.strict_schema,
                "id": "contract:schema", "tags": ["contract"],
            }))
        suite.extend(self.field_rules())
        suite.extend(self.rules)
        suite.extend(self.sla.rules(clock=clock))
        return suite

    def validate(self, table: Table, *, fail_on: str = "never", clock: Any = None, ctx: Any = None) -> ValidationReport:
        """Check ``table`` against the contract; raises only if ``fail_on`` says so."""
        validator = Validator(self.suite(clock=clock), fail_on=fail_on, dataset=self.dataset)
        report = validator.run(table, ctx)
        report.metadata.update({"contract_version": self.version, "owner": self.owner})
        report.raise_for(fail_on)
        return report

    def conform(self, table: Table, *, strict: bool = False) -> Table:
        """Cast ``table`` to the contract schema (dropping extra columns)."""
        missing = [name for name in self.schema.names if name not in table.schema]
        if missing:
            raise SchemaError(
                f"table lacks contract column(s) {', '.join(missing)} of {self.dataset!r}",
                details={"missing": missing},
            )
        try:
            return table.select(self.schema.names).with_schema(self.schema, strict=strict)
        except PipewrightError as exc:
            raise SchemaError(f"table does not conform to contract {self.dataset!r}: {exc.message}") from exc

    # -- serialisation --------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Document form accepted by :meth:`from_dict` (and writable as JSON)."""
        fields = []
        for field in self.schema:
            entry = field.to_dict()
            entry.update(self.constraints.get(field.name, {}))
            fields.append(entry)
        data: dict[str, Any] = {"dataset": self.dataset, "version": self.version}
        if self.owner:
            data["owner"] = self.owner
        if self.description:
            data["description"] = self.description
        data["schema"] = {"strict": self.strict_schema}
        data["fields"] = fields
        if self.rules:
            data["rules"] = [rule.to_config() for rule in self.rules]
        if not self.sla.is_empty():
            data["sla"] = self.sla.to_dict()
        if self.tags:
            data["tags"] = list(self.tags)
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data

    def to_toml(self) -> str:
        """Render the contract as a TOML document readable by :meth:`loads`."""
        return dumps_toml(self.to_dict())

    def save(self, path: str | os.PathLike[str]) -> None:
        """Write the contract as TOML or JSON, chosen by the file suffix."""
        target = os.fspath(path)
        if target.endswith(".json"):
            text = json.dumps(jsonable(self.to_dict()), indent=2) + "\n"
        elif target.endswith(".toml"):
            text = self.to_toml()
        else:
            raise ConfigError(f"contract files must end in .toml or .json: {target}", details={"path": target})
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(text)


def dumps_toml(document: Mapping[str, Any]) -> str:
    """Serialise a contract-shaped document to TOML.

    Scalars and lists of scalars become key/value pairs, mappings become
    ``[tables]`` and lists of mappings ``[[arrays of tables]]``.  Values
    without a TOML representation (``None``) are omitted.
    """
    lines: list[str] = []
    _toml_table(document, [], lines)
    return "\n".join(lines).strip() + "\n"


def _toml_table(table: Mapping[str, Any], path: list[str], lines: list[str]) -> None:
    nested: list[tuple[str, Any]] = []
    for key, value in table.items():
        if value is None:
            continue
        if isinstance(value, Mapping) or (
            isinstance(value, list) and value and all(isinstance(item, Mapping) for item in value)
        ):
            nested.append((key, value))
            continue
        lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    for key, value in nested:
        child = [*path, _toml_key(key)]
        if isinstance(value, Mapping):
            lines.extend(["", f"[{'.'.join(child)}]"])
            _toml_table(value, child, lines)
        else:
            for item in value:
                lines.extend(["", f"[[{'.'.join(child)}]]"])
                _toml_table(item, child, lines)


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            return ("-inf" if value < 0 else "inf") if math.isinf(value) else "nan"
        return repr(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return json.dumps(format_duration(value))
    if isinstance(value, (list, tuple)):
        if any(isinstance(item, Mapping) for item in value):
            return "[" + ", ".join(_toml_inline(item) for item in value) + "]"
        return "[" + ", ".join(_toml_value(item) for item in value if item is not None) + "]"
    if isinstance(value, Mapping):
        return _toml_inline(value)
    return json.dumps(str(jsonable(value)), ensure_ascii=False)


def _toml_inline(value: Any) -> str:
    if not isinstance(value, Mapping):
        return _toml_value(value)
    items = ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items() if v is not None)
    return "{ " + items + " }" if items else "{}"


def load_contract(source: str | os.PathLike[str] | Mapping[str, Any] | Contract) -> Contract:
    """Accept a contract, a document mapping or a file path."""
    if isinstance(source, Contract):
        return source
    if isinstance(source, Mapping):
        return Contract.from_dict(source)
    return Contract.load(source)


def parse_version(version: str) -> tuple[int, int, int]:
    """``"1.2"`` -> ``(1, 2, 0)``; raises :class:`ConfigError` for non-numeric versions."""
    match = _VERSION_RE.match(str(version).strip())
    if not match:
        raise ConfigError(f"invalid contract version {version!r}; expected MAJOR.MINOR.PATCH", details={"version": version})
    major, minor, patch = (int(part) if part else 0 for part in match.groups()[:3])
    return major, minor, patch


def _parse_fields(definitions: Sequence[Any], dataset: str) -> tuple[list[Field], dict[str, dict[str, Any]]]:
    fields: list[Field] = []
    constraints: dict[str, dict[str, Any]] = {}
    for position, definition in enumerate(definitions):
        if isinstance(definition, str):
            fields.append(Field.from_dict(definition))
            continue
        if not isinstance(definition, Mapping):
            raise ConfigError(f"contract {dataset!r}: field #{position} must be a table or 'name:type' string")
        unknown = sorted(set(definition) - _FIELD_KEYS - _CONSTRAINT_KEYS)
        if unknown:
            raise ConfigError(
                f"contract {dataset!r}: field {definition.get('name', position)!r} has unknown key(s): {', '.join(unknown)}",
                details={"unknown": unknown, "allowed": sorted(_FIELD_KEYS | _CONSTRAINT_KEYS)},
            )
        try:
            field = Field.from_dict({k: v for k, v in definition.items() if k in _FIELD_KEYS})
        except PipewrightError as exc:
            raise ConfigError(f"contract {dataset!r}: invalid field #{position}: {exc.message}") from exc
        spec = {k: v for k, v in definition.items() if k in _CONSTRAINT_KEYS}
        if "min" in spec and "exclusive_min" in spec or "max" in spec and "exclusive_max" in spec:
            raise ConfigError(f"contract {dataset!r}: field {field.name!r} mixes inclusive and exclusive bounds")
        if "checks" in spec and not isinstance(spec["checks"], list):
            raise ConfigError(f"contract {dataset!r}: 'checks' of field {field.name!r} must be a list of rules")
        if spec:
            constraints[field.name] = spec
        fields.append(field)
    return fields, constraints


def _optional_count(value: Any, option: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ConfigError(f"contract {option} must be a non-negative integer, got {value!r}")
    return value
