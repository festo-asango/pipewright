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
