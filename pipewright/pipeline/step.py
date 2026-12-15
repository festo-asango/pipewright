"""Steps: the nodes of a pipeline.

A :class:`Step` names a component (``csv``, ``filter``, ``jsonl`` ...) of a
given :class:`StepKind`, lists the steps whose outputs it consumes and holds
the component's options plus execution settings (retry policy, timeout,
caching, a run condition, tags).

Inputs are either positional (``["orders"]``) or named
(``{"left": "orders", "right": "customers"}``) for multi-input transforms
such as joins.
"""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import re
from typing import Any, Callable, Iterable, Mapping

from ..core.errors import ConfigError, suggest
from .retry import RetryPolicy
from .timeouts import parse_timeout

STEP_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*$")
INPUT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class StepKind(str, enum.Enum):
    """What a step does with data."""

    SOURCE = "source"
    TRANSFORM = "transform"
    SINK = "sink"
    VALIDATE = "validate"
    CUSTOM = "custom"

    def __str__(self) -> str:
        return self.value

    @classmethod
    def parse(cls, value: "str | StepKind", *, step: str | None = None) -> "StepKind":
        """Resolve a kind name, raising :class:`ConfigError` with a suggestion."""
        if isinstance(value, StepKind):
            return value
        key = str(value).strip().lower()
        try:
            return cls(key)
        except ValueError:
            names = [k.value for k in cls]
            hint = suggest(key, names)
            prefix = f"step {step!r}: " if step else ""
            message = f"{prefix}unknown step kind {value!r}; expected one of {', '.join(names)}"
            if hint:
                message += f" (did you mean {hint!r}?)"
            raise ConfigError(message, details={"step": step, "option": "kind"}) from None

    @property
    def takes_inputs(self) -> bool:
        return self is not StepKind.SOURCE

    @property
    def requires_inputs(self) -> bool:
        return self in (StepKind.TRANSFORM, StepKind.SINK, StepKind.VALIDATE)
