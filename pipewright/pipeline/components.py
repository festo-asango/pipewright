"""Resolving and invoking the components behind pipeline steps.

Components are looked up by name in the registries of
:mod:`pipewright.core.registry`; this module never imports the packages
that provide them.  :func:`load_builtin_components` imports those packages
opportunistically so their registrations happen, and tolerates any of them
being absent.

``validate`` steps accept either a transform (for example the ``validate``
transform registered by :mod:`pipewright.validate`) or a single rule from
:data:`~pipewright.core.registry.RULES`.  The reserved option ``on_failure``
(``"fail"`` or ``"warn"``) decides whether a failed validation stops the
step or only records warnings.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import logging
import threading
from typing import Any, Callable, Mapping, Sequence

from ..core.errors import ConfigError, NotFoundError, PipelineError, PipewrightError, ValidationFailed, suggest
from ..core.interfaces import Configurable, MultiInputTransform, Sink, Source, Transform, WriteResult
from ..core.registry import RULES, SINKS, SOURCES, TRANSFORMS, Registry
from ..core.table import Table
from .builder import StepFunction, normalize_result, resolve_function
from .step import Step, StepKind

log = logging.getLogger("pipewright.pipeline")

OPTIONAL_PACKAGES = ("pipewright.io", "pipewright.transforms", "pipewright.validate", "pipewright.sql")
VALIDATE_ON_FAILURE = ("fail", "warn")

_loaded: dict[str, bool] = {}
_load_lock = threading.Lock()


def load_builtin_components(*, force: bool = False) -> dict[str, bool]:
    """Import the packages that register built-in components.

    Returns ``{package: imported}``.  Packages that are not installed are
    skipped silently; a package whose registrations clash with components
    registered earlier is skipped with a warning.  Successful imports are
    remembered unless ``force`` is given; failed ones are retried next time.
    """
    with _load_lock:
        for package in OPTIONAL_PACKAGES:
            if _loaded.get(package) and not force:
                continue
            try:
                importlib.import_module(package)
            except ImportError as exc:
                log.debug("component package %s not available: %s", package, exc)
                _loaded[package] = False
            except PipewrightError as exc:
                log.warning("component package %s could not register its components: %s", package, exc)
                _loaded[package] = False
            else:
                _loaded[package] = True
        return {package: _loaded.get(package, False) for package in OPTIONAL_PACKAGES}


def registry_for(kind: StepKind) -> Registry[Any] | None:
    """Registry holding components of ``kind`` (``None`` for custom steps)."""
    return {
        StepKind.SOURCE: SOURCES,
        StepKind.TRANSFORM: TRANSFORMS,
        StepKind.SINK: SINKS,
        StepKind.VALIDATE: TRANSFORMS,
    }.get(kind)


def _unknown_type(step: Step, candidates: Sequence[str], what: str) -> ConfigError:
    hint = suggest(step.type, candidates)
    message = f"step {step.id!r}: unknown {what} {step.type!r}"
    if hint:
        message += f"; did you mean {hint!r}?"
    elif not candidates:
        message += " (no components of this kind are registered; is the providing package installed?)"
    return ConfigError(message, details={"step": step.id, "option": "type", "type": step.type})


def resolve_component_class(step: Step) -> Any:
    """Class (or step function) implementing ``step``.

    Raises :class:`ConfigError` naming the step and suggesting close names
    when the component type is unknown.
    """
    if step.kind is StepKind.CUSTOM:
        if step.function is not None:
            return step.function if isinstance(step.function, StepFunction) else StepFunction(step.function)
        return resolve_function(step.type, step=step.id)
    if step.kind is StepKind.VALIDATE:
        found = TRANSFORMS.find(step.type) or RULES.find(step.type)
        if found is None:
            raise _unknown_type(step, TRANSFORMS.names() + RULES.names(), "validator")
        return found
    registry = registry_for(step.kind)
    assert registry is not None
    try:
        return registry.get(step.type)
    except NotFoundError:
        raise _unknown_type(step, registry.names(), f"{step.kind.value} type") from None


def is_rule(cls: Any) -> bool:
    """True if ``cls`` came from the rule registry rather than the transforms."""
    return not (isinstance(cls, type) and issubclass(cls, Transform))


def split_validate_options(options: Mapping[str, Any], *, step: str) -> tuple[dict[str, Any], str]:
    """Separate the reserved ``on_failure`` option from component options."""
    remaining = dict(options)
    mode = str(remaining.pop("on_failure", "fail")).lower()
    if mode not in VALIDATE_ON_FAILURE:
        raise ConfigError(
            f"step {step!r}: on_failure must be one of {', '.join(VALIDATE_ON_FAILURE)}, got {mode!r}",
            details={"step": step, "option": "on_failure"},
        )
    return remaining, mode


@dataclasses.dataclass(frozen=True)
class OptionProblem:
    """A constructor option that is missing or not accepted by a component."""

    option: str
    message: str


def check_component_options(step: Step, cls: Any, options: Mapping[str, Any]) -> list[OptionProblem]:
    """Compare ``options`` with the constructor signature of ``cls``."""
    if not (isinstance(cls, type) and issubclass(cls, Configurable)):
        return []
    if step.kind is StepKind.VALIDATE:
        options, _ = split_validate_options(options, step=step.id)
    required, optional = cls.option_names()
    problems: list[OptionProblem] = []
    label = cls.name or cls.__name__
    for name in required:
        if name not in options:
            problems.append(OptionProblem(name, f"missing required option {name!r} for {label}"))
    if not cls.accepts_extra_options():
        known = required + optional
        for name in options:
            if name == "type" or name in known:
                continue
            hint = suggest(name, known)
            message = f"unknown option {name!r} for {label}"
            if hint:
                message += f"; did you mean {hint!r}?"
            problems.append(OptionProblem(name, message))
    return problems


class RuleAdapter:
    """Runs a validation rule as a pass-through step.

    The rule may expose ``apply(table, ctx)`` returning a table, or one of
    ``check``/``validate``/``evaluate`` returning a boolean, an object with
    ``passed``/``ok``/``success`` and optional ``failures``, or a list of
    failures.  A failing result raises :class:`ValidationFailed`.
    """

    def __init__(self, rule: Any, *, step: str) -> None:
        self.rule = rule
        self.step = step
        self.name = getattr(rule, "name", "") or type(rule).__name__

    def _call(self, table: Table, ctx: Any) -> Any:
        for method in ("check", "validate", "evaluate"):
            fn = getattr(self.rule, method, None)
            if callable(fn):
                return fn(table, ctx) if _accepts_two(fn) else fn(table)
        if callable(self.rule):
            return self.rule(table)
        raise ConfigError(
            f"step {self.step!r}: rule {self.name!r} has no check(), validate() or evaluate() method",
            details={"step": self.step},
        )

    def apply(self, table: Table, ctx: Any = None) -> Table:
        apply = getattr(self.rule, "apply", None)
        if callable(apply):
            result = apply(table, ctx)
            if isinstance(result, Table):
                return result
        else:
            result = self._call(table, ctx)
        passed, failures = interpret_check(result)
        if not passed:
            raise ValidationFailed(
                f"step {self.step!r}: rule {self.name!r} failed", failures, details={"step": self.step, "rule": self.name}
            )
        return table


def _accepts_two(fn: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return len(positional) >= 2 or any(p.kind is p.VAR_POSITIONAL for p in params)


def interpret_check(result: Any) -> tuple[bool, list[Any]]:
    """Normalise a rule's return value to ``(passed, failures)``."""
    if result is None:
        return True, []
    if isinstance(result, bool):
        return result, []
    for attr in ("passed", "ok", "success", "valid"):
        if hasattr(result, attr):
            failures = list(getattr(result, "failures", None) or [])
            return bool(getattr(result, attr)), failures
    if isinstance(result, (list, tuple)):
        return not result, list(result)
    return bool(result), []


@dataclasses.dataclass
class BuiltComponent:
    """A constructed component plus how to drive it."""

    step: Step
    instance: Any
    on_failure: str = "fail"
    options: dict[str, Any] = dataclasses.field(default_factory=dict)


def build_component(step: Step, options: Mapping[str, Any]) -> BuiltComponent:
    """Instantiate the component for ``step`` from already-resolved ``options``."""
    cls = resolve_component_class(step)
    if step.kind is StepKind.CUSTOM:
        return BuiltComponent(step, cls, options=dict(options))
    on_failure = "fail"
    component_options = dict(options)
    if step.kind is StepKind.VALIDATE:
        component_options, on_failure = split_validate_options(options, step=step.id)
    try:
        if isinstance(cls, type) and issubclass(cls, Configurable):
            instance = cls.from_options(component_options)
        else:
            instance = cls(**component_options)
    except ConfigError as exc:
        raise ConfigError(
            f"step {step.id!r} ({step.kind.value} {step.type!r}): {exc.message}",
            details={"step": step.id, **exc.details},
        ) from exc
    except TypeError as exc:
        raise ConfigError(f"step {step.id!r}: invalid options for {step.type!r}: {exc}", details={"step": step.id}) from exc
    if step.kind is StepKind.VALIDATE and is_rule(cls):
        instance = RuleAdapter(instance, step=step.id)
    _check_kind(step, instance)
    return BuiltComponent(step, instance, on_failure=on_failure, options=component_options)


def _check_kind(step: Step, instance: Any) -> None:
    expected: dict[StepKind, tuple[type, ...]] = {
        StepKind.SOURCE: (Source,),
        StepKind.TRANSFORM: (Transform,),
        StepKind.SINK: (Sink,),
        StepKind.VALIDATE: (Transform, RuleAdapter),
    }
    types = expected.get(step.kind)
    if types and not isinstance(instance, types):
        raise ConfigError(
            f"step {step.id!r}: component {step.type!r} is a {type(instance).__name__}, not a {step.kind.value}",
            details={"step": step.id, "option": "type"},
        )


@dataclasses.dataclass
class ComponentOutput:
    """What running a component produced."""

    table: Table | None
    rows_written: int | None = None
    write_result: WriteResult | None = None
    warnings: list[str] = dataclasses.field(default_factory=list)


def input_pairs(step: Step, tables: Mapping[str, Table]) -> list[tuple[str, Table]]:
    """``(input name, table)`` pairs; positional inputs are named by their step id."""
    pairs: list[tuple[str, Table]] = []
    for item in step.inputs:
        if item.step not in tables:
            raise PipelineError(
                f"step {step.id!r}: output of input step {item.step!r} is not available",
                details={"step": step.id, "input": item.step},
            )
        pairs.append((item.name or item.step, tables[item.step]))
    return pairs


def _single(step: Step, pairs: list[tuple[str, Table]]) -> Table:
    if len(pairs) != 1:
        raise PipelineError(
            f"{step.kind.value} step {step.id!r} takes exactly one input, got {len(pairs)}",
            details={"step": step.id, "option": "inputs"},
        )
    return pairs[0][1]


def _multi_inputs(step: Step, transform: MultiInputTransform, pairs: list[tuple[str, Table]]) -> dict[str, Table]:
    expected = tuple(transform.inputs)
    if step.has_named_inputs:
        named = dict(pairs)
        missing = [n for n in expected if n not in named]
        if missing:
            raise PipelineError(
                f"step {step.id!r}: transform {step.type!r} needs input(s) {', '.join(missing)}",
                details={"step": step.id, "option": "inputs", "expected": list(expected)},
            )
        return named
    if len(pairs) != len(expected):
        raise PipelineError(
            f"step {step.id!r}: transform {step.type!r} takes {len(expected)} inputs "
            f"({', '.join(expected)}), got {len(pairs)}",
            details={"step": step.id, "option": "inputs"},
        )
    return {name: table for name, (_, table) in zip(expected, pairs)}


def execute_component(built: BuiltComponent, tables: Mapping[str, Table], ctx: Any) -> ComponentOutput:
    """Run the component once with the upstream ``tables`` (keyed by step id)."""
    step = built.step
    pairs = input_pairs(step, tables)
    instance = built.instance
    if step.kind is StepKind.SOURCE:
        return ComponentOutput(_expect_table(step, instance.read(ctx), "read()"))
    if step.kind is StepKind.TRANSFORM:
        if isinstance(instance, MultiInputTransform):
            result = instance.apply_many(_multi_inputs(step, instance, pairs), ctx)
        else:
            result = instance.apply(_single(step, pairs), ctx)
        return ComponentOutput(_expect_table(step, result, "apply()"))
    if step.kind is StepKind.SINK:
        table = _single(step, pairs)
        written = instance.write(table, ctx)
        rows = written.rows_written if isinstance(written, WriteResult) else len(table)
        return ComponentOutput(table, rows, written if isinstance(written, WriteResult) else None)
    if step.kind is StepKind.VALIDATE:
        table = _single(step, pairs)
        try:
            result = instance.apply(table, ctx)
        except ValidationFailed as exc:
            if built.on_failure != "warn":
                raise
            return ComponentOutput(table, warnings=[exc.message, *(str(f) for f in exc.failures)])
        return ComponentOutput(_expect_table(step, result, "apply()") if result is not None else table)
    value = instance.invoke(pairs, ctx, built.options, step=step.id)
    if isinstance(value, WriteResult):
        return ComponentOutput(None, value.rows_written, value)
    return ComponentOutput(normalize_result(value, step=step.id))


def _expect_table(step: Step, value: Any, method: str) -> Table:
    if not isinstance(value, Table):
        raise PipelineError(
            f"step {step.id!r}: {step.type!r}.{method} returned {type(value).__name__}, expected a Table",
            details={"step": step.id},
        )
    return value


def describe_components() -> dict[str, list[str]]:
    """Names of all registered components per kind (after loading built-ins)."""
    load_builtin_components()
    return {
        "source": SOURCES.names(),
        "transform": TRANSFORMS.names(),
        "sink": SINKS.names(),
        "rule": RULES.names(),
    }
