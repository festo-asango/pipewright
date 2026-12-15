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


def _named_input(name: str, upstream: Any, step: str) -> StepInput:
    if not INPUT_NAME_RE.match(name):
        raise ConfigError(f"step {step!r}: invalid input name {name!r}", details={"step": step, "option": "inputs"})
    if not isinstance(upstream, str):
        raise ConfigError(
            f"step {step!r}: input {name!r} must name a step, got {upstream!r}", details={"step": step, "option": "inputs"}
        )
    return StepInput(_check_ref(upstream.strip(), step), name)


def _check_ref(ref: str, step: str) -> str:
    if not STEP_ID_RE.match(ref):
        raise ConfigError(f"step {step!r}: invalid input reference {ref!r}", details={"step": step, "option": "inputs"})
    if ref == step:
        raise ConfigError(f"step {step!r} cannot use its own output as input", details={"step": step, "option": "inputs"})
    return ref


def normalize_tags(value: Any, *, step: str) -> tuple[str, ...]:
    """Tags as a de-duplicated tuple of non-empty strings."""
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, Iterable):
        raise ConfigError(f"step {step!r}: tags must be a list of strings", details={"step": step, "option": "tags"})
    tags: list[str] = []
    for tag in value:
        if not isinstance(tag, str) or not tag.strip():
            raise ConfigError(f"step {step!r}: invalid tag {tag!r}", details={"step": step, "option": "tags"})
        tags.append(tag.strip())
    return tuple(dict.fromkeys(tags))


@dataclasses.dataclass(frozen=True)
class Step:
    """A single pipeline node.

    ``type`` is the component name looked up in the registry for ``kind``;
    custom steps may instead carry a Python ``function``.  ``retry``,
    ``timeout`` and ``cache`` left as ``None`` inherit the pipeline settings.
    """

    id: str
    kind: StepKind
    type: str = ""
    inputs: tuple[StepInput, ...] = ()
    options: Mapping[str, Any] = dataclasses.field(default_factory=dict)
    retry: RetryPolicy | None = None
    timeout: float | None = None
    cache: bool | None = None
    condition: str | None = None
    tags: tuple[str, ...] = ()
    description: str = ""
    enabled: bool = True
    function: Callable[..., Any] | None = dataclasses.field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not STEP_ID_RE.match(self.id):
            raise ConfigError(
                f"invalid step id {self.id!r}: start with a letter or underscore and use letters, digits, '_' or '-'",
                details={"step": self.id},
            )
        sid = self.id
        object.__setattr__(self, "kind", StepKind.parse(self.kind, step=sid))
        object.__setattr__(self, "inputs", parse_inputs(self.inputs, step=sid))
        if not isinstance(self.options, Mapping):
            raise ConfigError(f"step {sid!r}: options must be a table", details={"step": sid, "option": "options"})
        object.__setattr__(self, "options", dict(self.options))
        if not isinstance(self.type, str):
            raise ConfigError(f"step {sid!r}: type must be a string", details={"step": sid, "option": "type"})
        object.__setattr__(self, "type", self.type.strip())
        if self.function is not None and not callable(self.function):
            raise ConfigError(f"step {sid!r}: function must be callable", details={"step": sid, "option": "function"})
        if not self.type and self.function is None:
            what = "a type or a function" if self.kind is StepKind.CUSTOM else "a component type"
            raise ConfigError(f"step {sid!r} ({self.kind.value}) needs {what}", details={"step": sid, "option": "type"})
        if self.function is not None and self.kind is not StepKind.CUSTOM:
            raise ConfigError(
                f"step {sid!r}: only custom steps can wrap a Python function", details={"step": sid, "option": "function"}
            )
        if self.inputs and not self.kind.takes_inputs:
            raise ConfigError(f"source step {sid!r} cannot have inputs", details={"step": sid, "option": "inputs"})
        if not self.inputs and self.kind.requires_inputs:
            raise ConfigError(
                f"{self.kind.value} step {sid!r} needs at least one input", details={"step": sid, "option": "inputs"}
            )
        try:
            object.__setattr__(self, "retry", RetryPolicy.from_config(self.retry))
        except ConfigError as exc:
            raise ConfigError(f"step {sid!r}: {exc.message}", details={"step": sid, "option": "retry"}) from None
        object.__setattr__(self, "timeout", parse_timeout(self.timeout, step=sid))
        if self.cache is not None and not isinstance(self.cache, bool):
            raise ConfigError(f"step {sid!r}: cache must be true or false", details={"step": sid, "option": "cache"})
        if self.condition is not None:
            if not isinstance(self.condition, str):
                raise ConfigError(
                    f"step {sid!r}: condition must be an expression string", details={"step": sid, "option": "condition"}
                )
            object.__setattr__(self, "condition", self.condition.strip() or None)
        object.__setattr__(self, "tags", normalize_tags(self.tags, step=sid))
        if not isinstance(self.enabled, bool):
            raise ConfigError(f"step {sid!r}: enabled must be true or false", details={"step": sid, "option": "enabled"})

    # -- inputs -----------------------------------------------------------

    @property
    def input_ids(self) -> list[str]:
        """Upstream step ids in declaration order, without duplicates."""
        return list(dict.fromkeys(i.step for i in self.inputs))

    @property
    def has_named_inputs(self) -> bool:
        return bool(self.inputs) and self.inputs[0].name is not None

    @property
    def named_inputs(self) -> dict[str, str]:
        """Mapping of input name to upstream step id (empty for positional inputs)."""
        return {i.name: i.step for i in self.inputs if i.name}

    def depends_on(self, step_id: str) -> bool:
        return any(i.step == step_id for i in self.inputs)

    # -- derived views ----------------------------------------------------

    @property
    def component(self) -> str:
        """Component name, or the function's qualified name for function steps."""
        if self.type:
            return self.type
        fn = self.function
        return getattr(fn, "name", None) or getattr(fn, "__qualname__", None) or repr(fn)

    @property
    def label(self) -> str:
        return f"{self.id} ({self.kind.value}: {self.component})"

    def has_tag(self, *tags: str) -> bool:
        """True if the step carries any of ``tags``."""
        return any(t in self.tags for t in tags)

    def evolve(self, **changes: Any) -> "Step":
        """Copy with some fields replaced (and re-validated)."""
        unknown = [k for k in changes if k not in _FIELD_NAMES]
        if unknown:
            hint = suggest(unknown[0], _FIELD_NAMES)
            message = f"step {self.id!r} has no field {unknown[0]!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise ConfigError(message, details={"step": self.id, "option": unknown[0]})
        return dataclasses.replace(self, **changes)

    def with_options(self, **options: Any) -> "Step":
        """Copy with ``options`` merged over the current options."""
        merged = dict(self.options)
        merged.update(options)
        return dataclasses.replace(self, options=merged)

    def without_options(self, *names: str) -> "Step":
        return dataclasses.replace(self, options={k: v for k, v in self.options.items() if k not in names})

    def with_inputs(self, inputs: InputSpec) -> "Step":
        return dataclasses.replace(self, inputs=inputs)  # type: ignore[arg-type]

    def renamed_input(self, old: str, new: str) -> "Step":
        """Copy whose references to step ``old`` point to ``new``."""
        if not self.depends_on(old):
            return self
        inputs = tuple(StepInput(new if i.step == old else i.step, i.name) for i in self.inputs)
        return dataclasses.replace(self, inputs=inputs)

    def inputs_config(self) -> str | list[str] | dict[str, str] | None:
        """Inputs in the most compact configuration notation."""
        if not self.inputs:
            return None
        if self.has_named_inputs:
            return self.named_inputs
        if len(self.inputs) == 1:
            return self.inputs[0].step
        return [i.step for i in self.inputs]

    def to_dict(self) -> dict[str, Any]:
        """Canonical dictionary form; options are kept in an ``options`` table."""
        data: dict[str, Any] = {"id": self.id, "kind": self.kind.value, "type": self.component}
        inputs = self.inputs_config()
        if inputs is not None:
            data["inputs"] = inputs
        if self.options:
            data["options"] = dict(self.options)
        if self.retry is not None:
            data["retry"] = self.retry.to_dict()
        if self.timeout is not None:
            data["timeout"] = self.timeout
        if self.cache is not None:
            data["cache"] = self.cache
        if self.condition:
            data["condition"] = self.condition
        if self.tags:
            data["tags"] = list(self.tags)
        if self.description:
            data["description"] = self.description
        if not self.enabled:
            data["enabled"] = False
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Step":
        """Inverse of :meth:`to_dict` (strict: unknown keys are rejected)."""
        step_id = data.get("id")
        unknown = [k for k in data if k not in _FIELD_NAMES]
        if unknown:
            hint = suggest(unknown[0], _FIELD_NAMES)
            message = f"step {step_id!r}: unknown key {unknown[0]!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise ConfigError(message, details={"step": step_id, "option": unknown[0]})
        for required in ("id", "kind"):
            if required not in data:
                raise ConfigError(f"step definition is missing {required!r}", details={"step": step_id})
        return cls(
            id=data["id"],
            kind=data["kind"],
            type=data.get("type", ""),
            inputs=data.get("inputs", ()),
            options=data.get("options", {}),
            retry=data.get("retry"),
            timeout=data.get("timeout"),
            cache=data.get("cache"),
            condition=data.get("condition"),
            tags=data.get("tags", ()),
            description=data.get("description", ""),
            enabled=data.get("enabled", True),
            function=data.get("function"),
        )

    def signature(self) -> dict[str, Any]:
        """The parts of the step that determine its output (used for cache keys)."""
        data: dict[str, Any] = {
            "kind": self.kind.value,
            "type": self.type,
            "inputs": [str(i) for i in self.inputs],
            "options": dict(self.options),
        }
        if self.function is not None:
            data["function"] = function_identity(self.function)
        return data

    def __str__(self) -> str:
        return self.label

    def __hash__(self) -> int:
        # options are a mutable mapping, so hash only the identifying fields
        return hash((self.id, self.kind, self.type))


_FIELD_NAMES = tuple(f.name for f in dataclasses.fields(Step))


def function_identity(fn: Callable[..., Any]) -> str:
    """Stable identity of a Python callable: qualified name plus a bytecode digest."""
    target = getattr(fn, "fn", fn)
    module = getattr(target, "__module__", "") or ""
    qualname = getattr(target, "__qualname__", type(target).__name__)
    code = getattr(target, "__code__", None)
    digest = hashlib.sha256(code.co_code + repr(code.co_consts).encode()).hexdigest()[:12] if code else ""
    return f"{module}:{qualname}@{digest}" if digest else f"{module}:{qualname}"
