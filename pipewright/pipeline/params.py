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
