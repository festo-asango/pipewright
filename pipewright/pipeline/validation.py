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


@dataclasses.dataclass
class ValidationReport:
    """All problems found in a pipeline."""

    pipeline: str
    problems: list[Problem] = dataclasses.field(default_factory=list)
    cycle: list[str] | None = None

    @property
    def errors(self) -> list[Problem]:
        return [p for p in self.problems if p.is_error]

    @property
    def warnings(self) -> list[Problem]:
        return [p for p in self.problems if not p.is_error]

    @property
    def ok(self) -> bool:
        return not self.errors

    def for_step(self, step_id: str) -> list[Problem]:
        return [p for p in self.problems if p.step == step_id]

    def format(self) -> str:
        if not self.problems:
            return f"pipeline {self.pipeline!r} is valid"
        head = f"pipeline {self.pipeline!r}: {len(self.errors)} error(s), {len(self.warnings)} warning(s)"
        return "\n".join([head, *(f"  {p}" for p in self.problems)])

    def raise_for_errors(self) -> None:
        """Raise :class:`CycleError` or :class:`ConfigError` if there are errors."""
        if self.cycle:
            raise CycleError(self.cycle)
        errors = self.errors
        if not errors:
            return
        first = errors[0]
        message = str(first).removeprefix("error: ")
        if len(errors) > 1:
            message = f"{message} (and {len(errors) - 1} more problem(s))"
        raise ConfigError(
            message,
            details={"pipeline": self.pipeline, "step": first.step, "option": first.option, "problems": [str(e) for e in errors]},
        )

    def to_dict(self) -> dict[str, Any]:
        return {"pipeline": self.pipeline, "ok": self.ok, "problems": [p.to_dict() for p in self.problems]}


def _without_prefix(message: str, step_id: str) -> str:
    """Drop a leading ``step 'x': `` because problems name their step separately."""
    return message.removeprefix(f"step {step_id!r}: ")


class _Checker:
    def __init__(self, pipeline: Any, check_components: bool) -> None:
        self.pipeline = pipeline
        self.check_components = check_components
        self.steps: dict[str, Step] = {s.id: s for s in pipeline.steps}
        self.report = ValidationReport(pipeline.name)

    def add(self, severity: str, message: str, step: str | None = None, option: str | None = None, code: str = "invalid") -> None:
        self.report.problems.append(Problem(severity, message, step, option, code))

    def run(self) -> ValidationReport:
        if not self.steps:
            self.add(WARNING, "pipeline has no steps", code="empty")
        self.check_inputs()
        self.check_cycles()
        declared = set(self.pipeline.params)
        for step in self.steps.values():
            self.check_condition(step, declared)
            self.check_param_refs(step, declared)
            if self.check_components:
                self.check_component(step)
        self.check_usage()
        return self.report

    def check_inputs(self) -> None:
        for step in self.steps.values():
            for item in step.inputs:
                if item.step not in self.steps:
                    hint = suggest(item.step, self.steps)
                    message = f"input {item.step!r} is not a step of this pipeline"
                    if hint:
                        message += f"; did you mean {hint!r}?"
                    self.add(ERROR, message, step.id, "inputs", "unknown_input")
            if step.kind in (StepKind.SINK, StepKind.VALIDATE) and len(step.inputs) > 1:
                self.add(ERROR, f"{step.kind.value} steps take exactly one input, got {len(step.inputs)}", step.id, "inputs", "input_count")

    def check_cycles(self) -> None:
        dag = DAG.from_steps(self.steps.values(), strict=False)
        cycle = dag.find_cycle()
        if cycle:
            self.report.cycle = cycle
            self.add(ERROR, "dependency cycle: " + " -> ".join(cycle), cycle[0], "inputs", "cycle")

    def check_condition(self, step: Step, declared: set[str]) -> None:
        if not step.condition:
            return
        try:
            condition = Condition(step.condition, step=step.id)
        except ConfigError as exc:
            self.add(ERROR, _without_prefix(exc.message, step.id), step.id, "condition", "condition")
            return
        for name in condition.undeclared(declared):
            hint = suggest(name, declared)
            message = f"condition refers to undeclared parameter {name!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            self.add(ERROR, message, step.id, "condition", "unknown_param")

    def check_param_refs(self, step: Step, declared: set[str]) -> None:
        for option, value in self.pipeline.effective_options(step).items():
            for name in sorted(find_param_references(value) - declared):
                hint = suggest(name, declared)
                message = f"refers to undeclared parameter {name!r}"
                if hint:
                    message += f"; did you mean {hint!r}?"
                self.add(ERROR, message, step.id, option, "unknown_param")

    def check_component(self, step: Step) -> None:
        try:
            cls = resolve_component_class(step)
        except ConfigError as exc:
            self.add(ERROR, _without_prefix(exc.message, step.id), step.id, "type", "unknown_component")
            return
        if step.kind is StepKind.CUSTOM:
            return
        options = self.pipeline.effective_options(step)
        try:
            problems = check_component_options(step, cls, options)
        except ConfigError as exc:
            self.add(ERROR, _without_prefix(exc.message, step.id), step.id, exc.details.get("option"), "option")
            return
        for problem in problems:
            self.add(ERROR, problem.message, step.id, problem.option, "option")
        if step.kind is StepKind.TRANSFORM and isinstance(cls, type) and issubclass(cls, Transform):
            self.check_transform_inputs(step, cls)

    def check_transform_inputs(self, step: Step, cls: type) -> None:
        if issubclass(cls, MultiInputTransform):
            expected = tuple(cls.inputs)
            if step.has_named_inputs:
                names = set(step.named_inputs)
                for missing in [n for n in expected if n not in names]:
                    self.add(ERROR, f"{step.type!r} needs an input named {missing!r}", step.id, "inputs", "input_count")
                for extra in sorted(names - set(expected)):
                    hint = suggest(extra, expected)
                    message = f"{step.type!r} has no input named {extra!r}"
                    if hint:
                        message += f"; did you mean {hint!r}?"
                    self.add(ERROR, message, step.id, "inputs", "input_count")
            elif len(step.inputs) != len(expected):
                self.add(
                    ERROR,
                    f"{step.type!r} takes {len(expected)} inputs ({', '.join(expected)}), got {len(step.inputs)}",
                    step.id,
                    "inputs",
                    "input_count",
                )
        elif len(step.inputs) != 1:
            self.add(ERROR, f"{step.type!r} takes exactly one input, got {len(step.inputs)}", step.id, "inputs", "input_count")

    def check_usage(self) -> None:
        consumers: dict[str, list[Step]] = {sid: [] for sid in self.steps}
        for step in self.steps.values():
            for upstream in step.input_ids:
                if upstream in consumers:
                    consumers[upstream].append(step)
        for step in self.steps.values():
            readers = consumers[step.id]
            if step.kind in (StepKind.SOURCE, StepKind.TRANSFORM) and not readers:
                self.add(WARNING, "output is never used by another step", step.id, code="unused_output")
            if not step.enabled:
                for reader in readers:
                    if reader.enabled:
                        self.add(
                            WARNING,
                            f"depends on disabled step {step.id!r} and will be skipped",
                            reader.id,
                            "inputs",
                            "disabled_input",
                        )


def validate_pipeline(pipeline: Any, *, check_components: bool = True, load_components: bool = True) -> ValidationReport:
    """Inspect ``pipeline`` and return a :class:`ValidationReport`.

    ``check_components`` verifies component types and options against the
    registries (after importing built-in component packages when
    ``load_components`` is true).
    """
    if check_components and load_components:
        load_builtin_components()
    return _Checker(pipeline, check_components).run()


def check_pipeline(pipeline: Any, *, check_components: bool = True) -> ValidationReport:
    """Validate and raise on errors; returns the report (with warnings) otherwise."""
    report = validate_pipeline(pipeline, check_components=check_components)
    report.raise_for_errors()
    return report
