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


@dataclasses.dataclass(frozen=True)
class StepInput:
    """One input edge: the upstream ``step`` and, for named inputs, its ``name``."""

    step: str
    name: str | None = None

    def __str__(self) -> str:
        return f"{self.name}={self.step}" if self.name else self.step


InputSpec = str | Iterable[str] | Mapping[str, str] | Iterable[StepInput] | None


def parse_inputs(value: Any, *, step: str) -> tuple[StepInput, ...]:
    """Normalise the accepted input notations to a tuple of :class:`StepInput`.

    ``"raw"`` and ``["a", "b"]`` give positional inputs; a mapping gives
    named inputs; ``"left=orders"`` strings inside a list are named too.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    result: list[StepInput] = []
    if isinstance(value, Mapping):
        for name, upstream in value.items():
            result.append(_named_input(str(name), upstream, step))
    elif isinstance(value, Iterable):
        for item in value:
            if isinstance(item, StepInput):
                result.append(item)
            elif isinstance(item, str) and "=" in item:
                name, _, upstream = item.partition("=")
                result.append(_named_input(name.strip(), upstream.strip(), step))
            elif isinstance(item, str):
                result.append(StepInput(_check_ref(item.strip(), step)))
            else:
                raise ConfigError(
                    f"step {step!r}: inputs must be step ids, got {item!r}", details={"step": step, "option": "inputs"}
                )
    else:
        raise ConfigError(
            f"step {step!r}: inputs must be a step id, a list or a table of named inputs",
            details={"step": step, "option": "inputs"},
        )
    named = [i for i in result if i.name]
    if named and len(named) != len(result):
        raise ConfigError(
            f"step {step!r}: inputs cannot mix named and positional entries", details={"step": step, "option": "inputs"}
        )
    if named:
        names = [i.name for i in named]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise ConfigError(
                f"step {step!r}: input name {duplicates[0]!r} is used twice", details={"step": step, "option": "inputs"}
            )
    else:
        ids = [i.step for i in result]
        duplicates = sorted({s for s in ids if ids.count(s) > 1})
        if duplicates:
            raise ConfigError(
                f"step {step!r}: input {duplicates[0]!r} is listed twice; use named inputs to read a step twice",
                details={"step": step, "option": "inputs"},
            )
    return tuple(result)
