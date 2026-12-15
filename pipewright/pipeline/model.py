"""The :class:`Pipeline` model.

A pipeline is a named, ordered collection of :class:`~.step.Step` objects
plus parameter declarations, per-kind option defaults and run settings.
Steps are immutable; the pipeline replaces them when they change, so a step
object obtained earlier never changes underneath its holder.

Pipelines are built either from configuration files (see
:mod:`pipewright.pipeline.loader`) or in Python with the fluent methods::

    p = Pipeline("orders")
    p.source("raw", "csv", path="orders.csv")
    p.transform("paid", "filter", input="raw", where="status == 'paid'")
    p.sink("out", "jsonl", input="paid", path="out.jsonl")
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Iterable, Iterator, Mapping

from ..core.errors import ConfigError, PipelineError, suggest
from ..core.ids import stable_hash
from .builder import StepFunction, StepHandle, resolve_function
from .dag import DAG
from .params import ParamSpec, parse_param_specs, resolve_params
from .retry import RetryPolicy
from .step import Step, StepKind
from .timeouts import parse_timeout

_SETTINGS_KEYS = ("fail_fast", "max_workers", "retry", "timeout", "run_timeout", "cache")
_STEP_SETTINGS = ("retry", "timeout", "cache", "when", "condition", "tags", "description", "enabled")


@dataclasses.dataclass(frozen=True)
class PipelineSettings:
    """Run settings shared by all steps unless a step overrides them."""

    fail_fast: bool = True
    max_workers: int | None = None
    retry: RetryPolicy | None = None
    timeout: float | None = None
    run_timeout: float | None = None
    cache: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.fail_fast, bool):
            raise ConfigError("settings.fail_fast must be true or false", details={"option": "fail_fast"})
        if self.max_workers is not None and (
            isinstance(self.max_workers, bool) or not isinstance(self.max_workers, int) or self.max_workers < 1
        ):
            raise ConfigError("settings.max_workers must be a positive integer", details={"option": "max_workers"})
        try:
            object.__setattr__(self, "retry", RetryPolicy.from_config(self.retry))
        except ConfigError as exc:
            raise ConfigError(f"settings.retry: {exc.message}", details={"option": "retry"}) from None
        object.__setattr__(self, "timeout", parse_timeout(self.timeout))
        object.__setattr__(self, "run_timeout", parse_timeout(self.run_timeout))
        if not isinstance(self.cache, bool):
            raise ConfigError("settings.cache must be true or false", details={"option": "cache"})

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "PipelineSettings":
        if not data:
            return cls()
        if isinstance(data, PipelineSettings):
            return data
        if not isinstance(data, Mapping):
            raise ConfigError("'settings' must be a table")
        for key in data:
            if key not in _SETTINGS_KEYS:
                hint = suggest(key, _SETTINGS_KEYS)
                message = f"unknown pipeline setting {key!r}"
                if hint:
                    message += f"; did you mean {hint!r}?"
                raise ConfigError(message, details={"option": key})
        return cls(**dict(data))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if not self.fail_fast:
            data["fail_fast"] = False
        if self.max_workers is not None:
            data["max_workers"] = self.max_workers
        if self.retry is not None:
            data["retry"] = self.retry.to_dict()
        if self.timeout is not None:
            data["timeout"] = self.timeout
        if self.run_timeout is not None:
            data["run_timeout"] = self.run_timeout
        if self.cache:
            data["cache"] = True
        return data

    def replace(self, **changes: Any) -> "PipelineSettings":
        return dataclasses.replace(self, **changes)


def check_defaults_key(key: str) -> str:
    """Validate a ``defaults`` key: a step kind or ``kind.type``."""
    kind_name, sep, type_name = key.partition(".")
    try:
        kind = StepKind.parse(kind_name)
    except ConfigError:
        hint = suggest(kind_name, [k.value for k in StepKind])
        message = f"defaults key {key!r} must be a step kind or 'kind.type'"
        if hint:
            message += f"; did you mean {hint!r}?"
        raise ConfigError(message, details={"option": key}) from None
    if kind is StepKind.CUSTOM:
        raise ConfigError("defaults cannot target custom steps", details={"option": key})
    if sep and not type_name.strip():
        raise ConfigError(f"defaults key {key!r} has an empty component type", details={"option": key})
    return f"{kind.value}.{type_name.strip().lower()}" if type_name else kind.value


class Pipeline:
    """A named DAG of steps with parameters, defaults and settings."""

    def __init__(
        self,
        name: str,
        description: str = "",
        *,
        params: Mapping[str, Any] | None = None,
        defaults: Mapping[str, Mapping[str, Any]] | None = None,
        settings: PipelineSettings | Mapping[str, Any] | None = None,
        steps: Iterable[Step] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("pipeline name must be a non-empty string", details={"name": name})
        self.name = name.strip()
        self.description = description
        self.params: dict[str, ParamSpec] = parse_param_specs(params)
        self.defaults: dict[str, dict[str, Any]] = {}
        for key, options in (defaults or {}).items():
            self.set_defaults(key, **dict(options))
        self.settings = PipelineSettings.from_dict(settings)
        self.metadata: dict[str, Any] = dict(metadata or {})
        #: File the pipeline was loaded from, if any (not part of the definition).
        self.source_path: str | None = None
        self._steps: dict[str, Step] = {}
        for step in steps:
            self.add_step(step)

    # -- step collection ----------------------------------------------------

    @property
    def steps(self) -> list[Step]:
        """Steps in insertion order."""
        return list(self._steps.values())

    @property
    def step_ids(self) -> list[str]:
        return list(self._steps)

    def __len__(self) -> int:
        return len(self._steps)

    def __iter__(self) -> Iterator[Step]:
        return iter(list(self._steps.values()))

    def __contains__(self, step_id: object) -> bool:
        return step_id in self._steps

    def __getitem__(self, step_id: str) -> Step:
        return self.get(step_id)

    def get(self, step_id: str) -> Step:
        """The step called ``step_id``; :class:`PipelineError` with a hint otherwise."""
        try:
            return self._steps[step_id]
        except KeyError:
            hint = suggest(step_id, self._steps)
            message = f"pipeline {self.name!r} has no step {step_id!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise PipelineError(message, details={"pipeline": self.name, "step": step_id}) from None

    def find(self, step_id: str) -> Step | None:
        return self._steps.get(step_id)

    def add_step(self, step: Step, *, replace: bool = False) -> Step:
        """Append ``step``; an existing id is an error unless ``replace``."""
        if not isinstance(step, Step):
            raise ConfigError(f"expected a Step, got {type(step).__name__}")
        if step.id in self._steps and not replace:
            raise ConfigError(
                f"pipeline {self.name!r} already has a step {step.id!r}", details={"pipeline": self.name, "step": step.id}
            )
        self._steps[step.id] = step
        return step

    def replace_step(self, step: Step) -> Step:
        """Swap in a new version of an existing step, keeping its position."""
        self.get(step.id)
        self._steps[step.id] = step
        return step

    def remove_step(self, step_id: str, *, cascade: bool = False) -> list[str]:
        """Remove a step; with ``cascade`` also remove everything downstream.

        Without ``cascade`` removing a step that others consume is an error.
        Returns the removed ids.
        """
        self.get(step_id)
        dag = self.dag(strict=False)
        downstream = dag.ordered(dag.descendants(step_id))
        if downstream and not cascade:
            raise PipelineError(
                f"cannot remove step {step_id!r}: {', '.join(repr(d) for d in downstream)} depend on it",
                details={"step": step_id, "dependents": downstream},
            )
        removed = [step_id, *downstream]
        for sid in removed:
            self._steps.pop(sid, None)
        return removed

    def rename_step(self, old: str, new: str) -> Step:
        """Rename a step and update every input that refers to it."""
        step = self.get(old)
        if new in self._steps:
            raise ConfigError(f"pipeline {self.name!r} already has a step {new!r}", details={"step": new})
        renamed = step.evolve(id=new)
        self._steps = {
            (new if sid == old else sid): (renamed if sid == old else s.renamed_input(old, new))
            for sid, s in self._steps.items()
        }
        return renamed

    def steps_of_kind(self, kind: str | StepKind) -> list[Step]:
        wanted = StepKind.parse(kind)
        return [s for s in self._steps.values() if s.kind is wanted]

    def steps_with_tag(self, *tags: str) -> list[Step]:
        return [s for s in self._steps.values() if s.has_tag(*tags)]

    @property
    def sources(self) -> list[Step]:
        return self.steps_of_kind(StepKind.SOURCE)

    @property
    def sinks(self) -> list[Step]:
        return self.steps_of_kind(StepKind.SINK)

    def dependents(self, step_id: str) -> list[str]:
        """Steps that read ``step_id`` directly."""
        self.get(step_id)
        return [s.id for s in self._steps.values() if s.depends_on(step_id)]

    def dag(self, *, strict: bool = True) -> DAG:
        """Dependency graph; ``strict`` rejects inputs naming unknown steps."""
        return DAG.from_steps(self._steps.values(), strict=strict)

    # -- fluent building ----------------------------------------------------

    def add(
        self,
        kind: str | StepKind,
        step_id: str,
        type: str = "",
        *,
        input: Any = None,
        inputs: Any = None,
        options: Mapping[str, Any] | None = None,
        retry: Any = None,
        timeout: Any = None,
        cache: bool | None = None,
        when: str | None = None,
        condition: str | None = None,
        tags: Iterable[str] | str = (),
        description: str = "",
        enabled: bool = True,
        function: Callable[..., Any] | None = None,
        **component_options: Any,
    ) -> StepHandle:
        """Add a step and return a :class:`StepHandle` for further configuration.

        Keyword arguments that are not step settings become component
        options; use ``options={...}`` for options whose names clash with a
        setting (``timeout``, ``description`` ...).
        """
        if input is not None and inputs is not None:
            raise ConfigError(f"step {step_id!r}: pass either input= or inputs=, not both", details={"step": step_id})
        if when is not None and condition is not None:
            raise ConfigError(f"step {step_id!r}: pass either when= or condition=, not both", details={"step": step_id})
        merged = dict(options or {})
        merged.update(component_options)
        step = Step(
            id=step_id,
            kind=kind,  # type: ignore[arg-type]
            type=type,
            inputs=input if input is not None else inputs,
            options=merged,
            retry=retry,
            timeout=timeout,
            cache=cache,
            condition=when if when is not None else condition,
            tags=tags,  # type: ignore[arg-type]
            description=description,
            enabled=enabled,
            function=function,
        )
        self.add_step(step)
        return StepHandle(self, step.id)

    def source(self, step_id: str, type: str, **kwargs: Any) -> StepHandle:
        """Add a source step reading with component ``type``."""
        return self.add(StepKind.SOURCE, step_id, type, **kwargs)

    def transform(self, step_id: str, type: str, **kwargs: Any) -> StepHandle:
        """Add a transform step; give ``input=`` or ``inputs=``."""
        return self.add(StepKind.TRANSFORM, step_id, type, **kwargs)

    def sink(self, step_id: str, type: str, **kwargs: Any) -> StepHandle:
        """Add a sink step writing its input with component ``type``."""
        return self.add(StepKind.SINK, step_id, type, **kwargs)

    def validate(self, step_id: str, type: str = "validate", **kwargs: Any) -> StepHandle:
        """Add a validation step (a validating transform or a rule name)."""
        return self.add(StepKind.VALIDATE, step_id, type, **kwargs)

    def custom(self, step_id: str, function: Callable[..., Any] | str, **kwargs: Any) -> StepHandle:
        """Add a step running a Python function (or a registered/importable function name)."""
        if isinstance(function, str):
            resolve_function(function, step=step_id)
            return self.add(StepKind.CUSTOM, step_id, function, **kwargs)
        if isinstance(function, StepFunction):
            return self.add_function(function, step_id, **kwargs)
        return self.add(StepKind.CUSTOM, step_id, function=function, **kwargs)

    def add_function(self, function: StepFunction | Callable[..., Any], step_id: str | None = None, **kwargs: Any) -> StepHandle:
        """Add a :class:`StepFunction` using its decorator settings as defaults."""
        wrapped = function if isinstance(function, StepFunction) else StepFunction(function)
        if "input" in kwargs:
            if "inputs" in kwargs:
                raise ConfigError("pass either input= or inputs=, not both")
            kwargs["inputs"] = kwargs.pop("input")
        if "when" in kwargs:
            kwargs["condition"] = kwargs.pop("when")
        settings = {k: kwargs.pop(k) for k in list(kwargs) if k in _STEP_SETTINGS or k in ("inputs", "options")}
        if kwargs:
            settings["options"] = {**dict(settings.get("options") or {}), **kwargs}
        step = wrapped.to_step(step_id, **settings)
        self.add_step(step)
        return StepHandle(self, step.id)

    def step(self, fn: Callable[..., Any] | None = None, **settings: Any) -> Any:
        """Decorator adding a function as a custom step of this pipeline.

        ``@p.step`` uses the function name as step id; ``@p.step(id=...,
        input="raw", retry=2)`` passes settings.  The decorated name is bound
        to the resulting :class:`StepFunction`.
        """
        step_id = settings.pop("id", None)

        def decorate(func: Callable[..., Any]) -> StepFunction:
            wrapped = func if isinstance(func, StepFunction) else StepFunction(func)
            self.add_function(wrapped, step_id, **settings)
            return wrapped

        return decorate(fn) if fn is not None else decorate

    # -- parameters ---------------------------------------------------------

    def declare_param(
        self,
        name: str,
        type: str = "string",
        *,
        default: Any = None,
        required: bool = False,
        choices: Iterable[Any] | None = None,
        description: str = "",
        **constraints: Any,
    ) -> ParamSpec:
        """Declare (or redeclare) a run parameter."""
        unknown = [k for k in constraints if k not in ("minimum", "maximum", "pattern", "secret")]
        if unknown:
            raise ConfigError(f"parameter {name!r}: unknown setting {unknown[0]!r}", details={"param": name})
        spec = ParamSpec(
            name=name,
            type=type,  # type: ignore[arg-type]
            default=default,
            required=required,
            choices=tuple(choices) if choices is not None else None,
            description=description,
            **constraints,
        )
        self.params[name] = spec
        return spec

    def resolve_params(self, values: Mapping[str, Any] | None = None, *, allow_unknown: bool = False) -> dict[str, Any]:
        """Validated, typed parameter values for a run (defaults filled in)."""
        return resolve_params(self.params, values, allow_unknown=allow_unknown)

    # -- defaults and effective settings -----------------------------------

    def set_defaults(self, key: str | StepKind, **options: Any) -> None:
        """Merge default options for a step kind (``"source"``) or a component (``"source.csv"``)."""
        canonical = check_defaults_key(str(key))
        self.defaults.setdefault(canonical, {}).update(options)

    def effective_options(self, step: Step | str) -> dict[str, Any]:
        """Step options layered over kind defaults and component defaults."""
        step = self.get(step) if isinstance(step, str) else step
        options: dict[str, Any] = {}
        options.update(self.defaults.get(step.kind.value, {}))
        if step.type:
            options.update(self.defaults.get(f"{step.kind.value}.{step.type.lower()}", {}))
        options.update(step.options)
        return options

    def effective_retry(self, step: Step | str) -> RetryPolicy | None:
        step = self.get(step) if isinstance(step, str) else step
        return step.retry if step.retry is not None else self.settings.retry

    def effective_timeout(self, step: Step | str) -> float | None:
        step = self.get(step) if isinstance(step, str) else step
        return step.timeout if step.timeout is not None else self.settings.timeout

    def cache_enabled(self, step: Step | str) -> bool:
        step = self.get(step) if isinstance(step, str) else step
        return step.cache if step.cache is not None else self.settings.cache

    # -- copying and serialisation -----------------------------------------

    def copy(self, name: str | None = None) -> "Pipeline":
        """Independent copy (steps are immutable and shared)."""
        clone = Pipeline(
            name or self.name,
            self.description,
            settings=self.settings,
            metadata=dict(self.metadata),
        )
        clone.params = dict(self.params)
        clone.defaults = {k: dict(v) for k, v in self.defaults.items()}
        clone._steps = dict(self._steps)
        clone.source_path = self.source_path
        return clone

    def to_dict(self) -> dict[str, Any]:
        """Canonical dictionary (see :meth:`from_dict`)."""
        data: dict[str, Any] = {"name": self.name}
        if self.description:
            data["description"] = self.description
        if self.params:
            data["params"] = {name: spec.to_dict() for name, spec in self.params.items()}
        if self.defaults:
            data["defaults"] = {k: dict(v) for k, v in self.defaults.items()}
        settings = self.settings.to_dict()
        if settings:
            data["settings"] = settings
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        data["steps"] = [s.to_dict() for s in self._steps.values()]
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Pipeline":
        """Build from the canonical form produced by :meth:`to_dict`."""
        if "name" not in data:
            raise ConfigError("pipeline definition is missing 'name'")
        steps = []
        for entry in data.get("steps", []):
            entry = dict(entry)
            if entry.get("kind") == StepKind.CUSTOM.value and ":" in str(entry.get("type", "")):
                entry["function"] = resolve_function(entry.pop("type"), step=entry.get("id"))
            steps.append(Step.from_dict(entry))
        return cls(
            data["name"],
            data.get("description", ""),
            params=data.get("params"),
            defaults=data.get("defaults"),
            settings=data.get("settings"),
            metadata=data.get("metadata"),
            steps=steps,
        )

    def fingerprint(self) -> str:
        """Content hash of the definition; changes whenever a step or setting changes."""
        payload = self.to_dict()
        payload["steps"] = [s.signature() | {"id": s.id, "enabled": s.enabled} for s in self._steps.values()]
        return stable_hash(payload)

    def describe(self) -> str:
        """Multi-line overview of parameters and steps."""
        lines = [f"pipeline {self.name}" + (f" - {self.description}" if self.description else "")]
        if self.params:
            lines.append("parameters:")
            lines.extend(f"  {spec.describe()}" for spec in self.params.values())
        lines.append(f"steps ({len(self._steps)}):")
        for step in self._steps.values():
            inputs = f" <- {', '.join(str(i) for i in step.inputs)}" if step.inputs else ""
            flags = []
            if not step.enabled:
                flags.append("disabled")
            if step.condition:
                flags.append(f"when {step.condition}")
            if step.tags:
                flags.append("tags " + ",".join(step.tags))
            suffix = f"  [{'; '.join(flags)}]" if flags else ""
            lines.append(f"  {step.label}{inputs}{suffix}")
        return "\n".join(lines)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Pipeline):
            return NotImplemented
        return self.to_dict() == other.to_dict()

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return f"<Pipeline {self.name!r}: {len(self._steps)} steps>"
