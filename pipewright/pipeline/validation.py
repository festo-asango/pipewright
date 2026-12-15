"""Static validation of pipeline definitions.

:func:`validate_pipeline` inspects a pipeline without running it and
reports every problem it finds, each naming the step and (where relevant)
the option involved:

* inputs referring to unknown steps, and dependency cycles;
* input counts that do not fit the step kind or a multi-input transform;
* unknown component types and missing or unknown component options
  (checked against the constructor of the registered class);
* ``${param.X}`` placeholders and conditions using undeclared parameters;
* invalid conditions;
* outputs nobody consumes and enabled steps depending on disabled ones
  (warnings).
"""

from __future__ import annotations

import dataclasses
from typing import Any

from ..core.errors import ConfigError, CycleError, suggest
from ..core.interfaces import MultiInputTransform, Transform
from .components import check_component_options, load_builtin_components, resolve_component_class
from .conditions import Condition
from .dag import DAG
from .params import find_param_references
from .step import Step, StepKind

ERROR = "error"
WARNING = "warning"


@dataclasses.dataclass(frozen=True)
class Problem:
    """One finding of :func:`validate_pipeline`."""

    severity: str
    message: str
    step: str | None = None
    option: str | None = None
    code: str = "invalid"

    @property
    def is_error(self) -> bool:
        return self.severity == ERROR

    def __str__(self) -> str:
        where = ""
        if self.step:
            where = f"step {self.step!r}"
            if self.option:
                where += f", option {self.option!r}"
            where += ": "
        return f"{self.severity}: {where}{self.message}"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"severity": self.severity, "code": self.code, "message": self.message}
        if self.step:
            data["step"] = self.step
        if self.option:
            data["option"] = self.option
        return data
