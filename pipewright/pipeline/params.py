"""Pipeline parameter declarations, validation and run-time substitution.

Pipelines declare the parameters they accept (``date``, ``env``, ``limit``
...) with a logical :class:`~pipewright.core.types.DataType`, an optional
default, a ``required`` flag and an optional list of allowed ``choices``.
Values supplied for a run (usually strings from the command line) are coerced
to the declared type and checked before any step executes.

Step options reference parameters with ``${param.NAME}`` placeholders; they
are substituted just before a step runs by :func:`substitute_options`.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any, Iterable, Mapping

from ..core.config import interpolate
from ..core.errors import ConfigError, TypeCoercionError, suggest
from ..core.types import DataType, coerce, compare_values, type_of

PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PARAM_REF_RE = re.compile(r"\$\{param\.(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}")
SECRET_MASK = "***"

_SPEC_KEYS = ("type", "default", "required", "choices", "description", "min", "max", "pattern", "secret")


@dataclasses.dataclass(frozen=True)
class ParamSpec:
    """Declaration of one pipeline parameter.

    ``default`` is coerced to ``type`` on construction.  ``minimum`` and
    ``maximum`` bound comparable values (numbers, dates, strings); ``pattern``
    is a regular expression a string value must fully match.  ``secret``
    parameters are masked in run summaries and events.
    """

    name: str
    type: DataType = DataType.STRING
    default: Any = None
    required: bool = False
    choices: tuple[Any, ...] | None = None
    description: str = ""
    minimum: Any = None
    maximum: Any = None
    pattern: str | None = None
    secret: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not PARAM_NAME_RE.match(self.name):
            raise ConfigError(
                f"invalid parameter name {self.name!r}: use letters, digits and underscores",
                details={"param": self.name},
            )
        try:
            object.__setattr__(self, "type", DataType.parse(self.type))
        except TypeCoercionError:
            raise ConfigError(
                f"parameter {self.name!r} has unknown type {self.type!r}",
                details={"param": self.name, "type": str(self.type)},
            ) from None
        if self.pattern is not None:
            try:
                re.compile(self.pattern)
            except re.error as exc:
                raise ConfigError(
                    f"parameter {self.name!r} has an invalid pattern: {exc}", details={"param": self.name}
                ) from None
        if self.choices is not None:
            if isinstance(self.choices, (str, bytes)) or not isinstance(self.choices, Iterable):
                raise ConfigError(f"choices of parameter {self.name!r} must be a list", details={"param": self.name})
            choices = tuple(self._coerce(c, "choice") for c in self.choices)
            if not choices:
                raise ConfigError(f"parameter {self.name!r} declares an empty choices list", details={"param": self.name})
            object.__setattr__(self, "choices", choices)
        for bound in ("minimum", "maximum"):
            value = getattr(self, bound)
            if value is not None:
                object.__setattr__(self, bound, self._coerce(value, bound))
        if self.default is not None:
            if self.required:
                raise ConfigError(
                    f"parameter {self.name!r} cannot be required and have a default",
                    details={"param": self.name},
                )
            default = self._coerce(self.default, "default")
            self.check(default, what="default")
            object.__setattr__(self, "default", default)

    def _coerce(self, value: Any, what: str) -> Any:
        try:
            # Lists stay lenient so that ``a,b,c`` from a command line works.
            return coerce(value, self.type, strict=self.type is not DataType.LIST)
        except TypeCoercionError as exc:
            raise ConfigError(
                f"{what} of parameter {self.name!r} is not a valid {self.type.value}: {exc.message}",
                details={"param": self.name, "value": value},
            ) from None

    @property
    def has_default(self) -> bool:
        return self.default is not None

    def coerce(self, value: Any) -> Any:
        """Convert ``value`` to the declared type and check constraints."""
        converted = self._coerce(value, "value")
        if converted is not None:
            self.check(converted)
        return converted

    def check(self, value: Any, *, what: str = "value") -> None:
        """Raise :class:`ConfigError` if ``value`` violates a constraint."""
        if value is None:
            return
        if self.choices is not None and value not in self.choices:
            allowed = ", ".join(repr(c) for c in self.choices)
            raise ConfigError(
                f"{what} {value!r} of parameter {self.name!r} is not one of: {allowed}",
                details={"param": self.name, "value": value, "choices": list(self.choices)},
            )
        if self.minimum is not None and _less(value, self.minimum):
            raise ConfigError(
                f"{what} {value!r} of parameter {self.name!r} is below the minimum {self.minimum!r}",
                details={"param": self.name, "value": value},
            )
        if self.maximum is not None and _less(self.maximum, value):
            raise ConfigError(
                f"{what} {value!r} of parameter {self.name!r} is above the maximum {self.maximum!r}",
                details={"param": self.name, "value": value},
            )
        if self.pattern is not None and not re.fullmatch(self.pattern, str(value)):
            raise ConfigError(
                f"{what} {value!r} of parameter {self.name!r} does not match pattern {self.pattern!r}",
                details={"param": self.name, "value": value},
            )

    def resolve(self, value: Any = None, *, supplied: bool = False) -> Any:
        """Final value for a run: the coerced ``value`` or the default."""
        if supplied and value is not None:
            return self.coerce(value)
        if self.required:
            raise ConfigError(f"missing required parameter {self.name!r}", details={"param": self.name})
        return self.default

    def display(self, value: Any) -> Any:
        """Value as it may appear in logs and summaries."""
        return SECRET_MASK if self.secret and value is not None else value

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.type.value}
        if self.default is not None:
            data["default"] = _plain(self.default)
        if self.required:
            data["required"] = True
        if self.choices is not None:
            data["choices"] = [_plain(c) for c in self.choices]
        if self.description:
            data["description"] = self.description
        if self.minimum is not None:
            data["min"] = _plain(self.minimum)
        if self.maximum is not None:
            data["max"] = _plain(self.maximum)
        if self.pattern is not None:
            data["pattern"] = self.pattern
        if self.secret:
            data["secret"] = True
        return data

    @classmethod
    def from_config(cls, name: str, value: Any) -> "ParamSpec":
        """Build a spec from a config entry.

        A table gives the full declaration (``{type = "int", default = 3}``);
        any other value is a default whose type is inferred from it.
        """
        if isinstance(value, ParamSpec):
            return dataclasses.replace(value, name=name)
        if not isinstance(value, Mapping):
            inferred = type_of(value)
            if inferred in (DataType.NULL, DataType.ANY):
                inferred = DataType.STRING
            return cls(name=name, type=inferred, default=value)
        unknown = [k for k in value if k not in _SPEC_KEYS]
        if unknown:
            key = unknown[0]
            hint = suggest(key, _SPEC_KEYS)
            message = f"parameter {name!r} has unknown setting {key!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise ConfigError(message, details={"param": name, "setting": key})
        type_name = value.get("type")
        if type_name is None:
            default = value.get("default")
            type_name = type_of(default).value if default is not None else DataType.STRING.value
        choices = value.get("choices")
        return cls(
            name=name,
            type=type_name,
            default=value.get("default"),
            required=bool(value.get("required", False)),
            choices=tuple(choices) if isinstance(choices, (list, tuple)) else choices,
            description=str(value.get("description", "")),
            minimum=value.get("min"),
            maximum=value.get("max"),
            pattern=value.get("pattern"),
            secret=bool(value.get("secret", False)),
        )

    def describe(self) -> str:
        """One-line summary such as ``date: date (required) - run date``."""
        parts = [f"{self.name}: {self.type.value}"]
        if self.required:
            parts.append("(required)")
        elif self.default is not None:
            parts.append(f"= {self.display(self.default)!r}")
        if self.choices is not None:
            parts.append("[" + "|".join(str(c) for c in self.choices) + "]")
        text = " ".join(parts)
        return f"{text} - {self.description}" if self.description else text


def _less(a: Any, b: Any) -> bool:
    try:
        return compare_values(a, b) < 0
    except TypeError:  # pragma: no cover - compare_values never raises
        return False


def _plain(value: Any) -> Any:
    """Make a coerced value representable in TOML/JSON."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    return str(value)


def parse_param_specs(data: Mapping[str, Any] | None) -> dict[str, ParamSpec]:
    """Parse a ``[params]`` table into specs keyed by name."""
    if not data:
        return {}
    if not isinstance(data, Mapping):
        raise ConfigError("'params' must be a table mapping parameter names to declarations")
    return {name: ParamSpec.from_config(name, value) for name, value in data.items()}


def resolve_params(
    specs: Mapping[str, ParamSpec],
    values: Mapping[str, Any] | None = None,
    *,
    allow_unknown: bool = False,
) -> dict[str, Any]:
    """Validate supplied ``values`` against ``specs`` and fill in defaults.

    Every declared parameter appears in the result (``None`` when optional
    and unset).  All problems are collected and reported together in one
    :class:`ConfigError` whose ``details["problems"]`` lists them.
    """
    values = dict(values or {})
    resolved: dict[str, Any] = {}
    problems: list[str] = []
    for name, value in values.items():
        if name in specs:
            continue
        if allow_unknown:
            resolved[name] = value
            continue
        hint = suggest(name, specs)
        problems.append(f"unknown parameter {name!r}" + (f"; did you mean {hint!r}?" if hint else ""))
    for name, spec in specs.items():
        try:
            resolved[name] = spec.resolve(values.get(name), supplied=name in values)
        except ConfigError as exc:
            problems.append(exc.message)
    if problems:
        summary = problems[0] if len(problems) == 1 else f"{len(problems)} parameter problems: " + "; ".join(problems)
        raise ConfigError(summary, details={"problems": problems})
    return resolved


def parse_param_assignments(items: Iterable[str]) -> dict[str, str]:
    """Parse ``NAME=VALUE`` strings (e.g. from ``--param``) into a dictionary."""
    result: dict[str, str] = {}
    for item in items:
        name, sep, value = item.partition("=")
        name = name.strip()
        if not sep or not name:
            raise ConfigError(f"parameter assignment {item!r} must look like NAME=VALUE", details={"value": item})
        if not PARAM_NAME_RE.match(name):
            raise ConfigError(f"invalid parameter name {name!r} in {item!r}", details={"param": name})
        result[name] = value.strip()
    return result


def find_param_references(value: Any) -> set[str]:
    """Names of all ``${param.NAME}`` placeholders inside ``value``."""
    found: set[str] = set()
    if isinstance(value, str):
        found.update(m.group("name") for m in PARAM_REF_RE.finditer(value))
    elif isinstance(value, Mapping):
        for item in value.values():
            found |= find_param_references(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            found |= find_param_references(item)
    return found


def substitute_params(value: Any, params: Mapping[str, Any], *, where: str = "value") -> Any:
    """Replace ``${param.NAME}`` placeholders in ``value``.

    A string consisting of a single placeholder takes the parameter's typed
    value; embedded placeholders are formatted as text.  Unresolved
    placeholders raise a :class:`ConfigError` naming ``where``.
    """
    present = {k: ("" if v is None else v) for k, v in params.items()}
    result = interpolate(value, {}, params=present)
    leftover = find_param_references(result)
    if leftover:
        name = sorted(leftover)[0]
        hint = suggest(name, params)
        message = f"{where} references undefined parameter {name!r}"
        if hint:
            message += f"; did you mean {hint!r}?"
        raise ConfigError(message, details={"param": name, "where": where})
    return result


def substitute_options(options: Mapping[str, Any], params: Mapping[str, Any], *, step: str) -> dict[str, Any]:
    """Substitute parameters in every option of ``step``, naming the option on error."""
    return {
        key: substitute_params(value, params, where=f"option {key!r} of step {step!r}")
        for key, value in options.items()
    }


def mask_params(params: Mapping[str, Any], specs: Mapping[str, ParamSpec]) -> dict[str, Any]:
    """Copy of ``params`` with secret values replaced by ``***``."""
    return {name: specs[name].display(value) if name in specs else value for name, value in params.items()}
