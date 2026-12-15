"""Fluent pipeline authoring: step handles and Python function steps.

:class:`StepHandle` is what the builder methods of
:class:`~pipewright.pipeline.model.Pipeline` return.  It configures the step
it refers to in place and can chain further steps that consume it::

    p = Pipeline("orders")
    (p.source("raw", "csv", path="orders.csv")
      .transform("paid", "filter", where="status == 'paid'")
      .retry(3, delay=0.5)
      .sink("out", "jsonl", path="out.jsonl"))

The :func:`step` decorator turns a plain function into a
:class:`StepFunction` that can be added to pipelines as a ``custom`` step.
Function parameters are bound by name: ``ctx`` receives the run context,
parameters named after an input (or upstream step) receive that table,
``tables`` receives all inputs, other names are filled from step options, and
any remaining inputs are passed positionally.
"""

from __future__ import annotations

import functools
import importlib
import inspect
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..core.errors import ConfigError, NotFoundError, PipelineError, suggest
from ..core.interfaces import WriteResult
from ..core.registry import Registry
from ..core.table import Table
from .retry import RetryPolicy
from .step import Step, StepKind

#: Named Python functions usable as ``custom`` steps from config files.
STEP_FUNCTIONS: Registry[Any] = Registry("step function")

_CONTEXT_PARAMS = ("ctx", "context")
_ALL_TABLES_PARAMS = ("tables", "inputs")


class StepFunction:
    """A Python callable packaged with the step settings it should run with.

    Calling the object calls the wrapped function unchanged, so decorated
    functions stay directly testable.
    """

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        id: str | None = None,
        inputs: Any = None,
        options: Mapping[str, Any] | None = None,
        retry: Any = None,
        timeout: Any = None,
        cache: bool | None = None,
        condition: str | None = None,
        tags: Iterable[str] | str = (),
        description: str | None = None,
        name: str | None = None,
    ) -> None:
        if not callable(fn):
            raise ConfigError(f"step function must be callable, got {fn!r}")
        functools.update_wrapper(self, fn)
        self.fn = fn
        self.id = id or getattr(fn, "__name__", "function")
        self.inputs = inputs
        self.options = dict(options or {})
        self.retry = retry
        self.timeout = timeout
        self.cache = cache
        self.condition = condition
        self.tags = tags
        doc = inspect.getdoc(fn) or ""
        self.description = description if description is not None else (doc.splitlines()[0] if doc else "")
        self.registered_name = name
        self.signature = inspect.signature(fn)

    @property
    def name(self) -> str:
        """Registry name if registered, else an importable ``module:qualname`` reference."""
        if self.registered_name:
            return self.registered_name
        return f"{getattr(self.fn, '__module__', '')}:{getattr(self.fn, '__qualname__', self.id)}"

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.fn(*args, **kwargs)

    def __repr__(self) -> str:
        return f"<StepFunction {self.name}>"

    def to_step(self, step_id: str | None = None, *, inputs: Any = None, **overrides: Any) -> Step:
        """A ``custom`` :class:`Step` running this function."""
        options = dict(self.options)
        options.update(overrides.pop("options", {}) or {})
        settings: dict[str, Any] = {
            "retry": self.retry,
            "timeout": self.timeout,
            "cache": self.cache,
            "condition": self.condition,
            "tags": self.tags,
            "description": self.description,
        }
        settings.update(overrides)
        return Step(
            id=step_id or self.id,
            kind=StepKind.CUSTOM,
            type=self.registered_name or "",
            inputs=inputs if inputs is not None else self.inputs,
            options=options,
            function=self,
            **settings,
        )

    # -- invocation ---------------------------------------------------------

    def bind(
        self,
        tables: Sequence[tuple[str, Table]],
        ctx: Any,
        options: Mapping[str, Any],
        *,
        step: str,
    ) -> tuple[list[Any], dict[str, Any]]:
        """Work out the call arguments; ``tables`` holds ``(input name, table)`` pairs."""
        by_name = dict(tables)
        params = list(self.signature.parameters.values())
        accepts_kwargs = any(p.kind is p.VAR_KEYWORD for p in params)
        var_positional = any(p.kind is p.VAR_POSITIONAL for p in params)
        kwargs: dict[str, Any] = {}
        used_tables: set[str] = set()
        used_options: set[str] = set()
        unfilled: list[inspect.Parameter] = []
        for param in params:
            if param.kind in (param.VAR_KEYWORD, param.VAR_POSITIONAL):
                continue
            if param.name in _CONTEXT_PARAMS:
                kwargs[param.name] = ctx
            elif param.name in by_name:
                kwargs[param.name] = by_name[param.name]
                used_tables.add(param.name)
            elif param.name in _ALL_TABLES_PARAMS:
                kwargs[param.name] = dict(by_name)
                used_tables.update(by_name)
            elif param.name in options:
                kwargs[param.name] = options[param.name]
                used_options.add(param.name)
            else:
                unfilled.append(param)
        remaining = [table for name, table in tables if name not in used_tables]
        args: list[Any] = []
        for param in unfilled:
            if remaining and param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD):
                if param.kind is param.POSITIONAL_ONLY:
                    args.append(remaining.pop(0))
                else:
                    kwargs[param.name] = remaining.pop(0)
            elif param.default is param.empty:
                raise ConfigError(
                    f"step {step!r}: parameter {param.name!r} of {self.name}() matches no input or option",
                    details={"step": step, "option": param.name},
                )
        if remaining:
            if not var_positional:
                raise ConfigError(
                    f"step {step!r}: {self.name}() does not accept {len(remaining)} more input table(s)",
                    details={"step": step, "option": "inputs"},
                )
            args.extend(remaining)
        extra = [k for k in options if k not in used_options]
        if extra:
            if not accepts_kwargs:
                known = [p.name for p in params]
                hint = suggest(extra[0], known)
                message = f"step {step!r}: {self.name}() has no parameter for option {extra[0]!r}"
                if hint:
                    message += f"; did you mean {hint!r}?"
                raise ConfigError(message, details={"step": step, "option": extra[0]})
            for key in extra:
                kwargs[key] = options[key]
        return args, kwargs

    def invoke(self, tables: Sequence[tuple[str, Table]], ctx: Any, options: Mapping[str, Any], *, step: str) -> Any:
        args, kwargs = self.bind(tables, ctx, options, step=step)
        return self.fn(*args, **kwargs)


def step(
    fn: Callable[..., Any] | None = None,
    *,
    id: str | None = None,
    input: Any = None,
    inputs: Any = None,
    register: bool | str = False,
    **settings: Any,
) -> Any:
    """Decorator turning a function into a :class:`StepFunction`.

    Usable bare (``@step``) or with settings
    (``@step(input="raw", retry=3, register=True)``).  ``register`` adds
    the function to :data:`STEP_FUNCTIONS` under its name (or the given
    string) so pipeline files can refer to it with ``type = "name"``.
    """
    if input is not None and inputs is not None:
        raise ConfigError("pass either input= or inputs=, not both")

    def decorate(func: Callable[..., Any]) -> StepFunction:
        name = register if isinstance(register, str) else (func.__name__ if register else None)
        wrapped = StepFunction(func, id=id, inputs=input if input is not None else inputs, name=name, **settings)
        if name:
            STEP_FUNCTIONS.add(name, wrapped, replace=True)
        return wrapped

    return decorate(fn) if fn is not None else decorate


def register_function(fn: Callable[..., Any], name: str | None = None, *, replace: bool = False) -> StepFunction:
    """Register ``fn`` in :data:`STEP_FUNCTIONS` and return it as a :class:`StepFunction`."""
    wrapped = fn if isinstance(fn, StepFunction) else StepFunction(fn)
    key = name or wrapped.registered_name or wrapped.id
    wrapped.registered_name = key
    STEP_FUNCTIONS.add(key, wrapped, replace=replace)
    return wrapped


def resolve_function(reference: str | Callable[..., Any], *, step: str | None = None) -> StepFunction:
    """Find a step function by registry name or ``package.module:attribute`` path."""
    if isinstance(reference, StepFunction):
        return reference
    if callable(reference):
        return StepFunction(reference)
    where = f"step {step!r}: " if step else ""
    if reference in STEP_FUNCTIONS:
        return STEP_FUNCTIONS.get(reference)
    module_name, sep, attr = reference.partition(":")
    if not sep:
        module_name, _, attr = reference.rpartition(".")
    if not module_name or not attr:
        hint = suggest(reference, STEP_FUNCTIONS.names())
        message = f"{where}unknown step function {reference!r}"
        if hint:
            message += f"; did you mean {hint!r}?"
        raise ConfigError(message, details={"step": step, "option": "type"})
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise ConfigError(
            f"{where}cannot import module {module_name!r} for step function {reference!r}: {exc}",
            details={"step": step, "option": "type"},
        ) from None
    target: Any = module
    for part in attr.split("."):
        target = getattr(target, part, None)
        if target is None:
            raise ConfigError(
                f"{where}module {module_name!r} has no attribute {attr!r}", details={"step": step, "option": "type"}
            )
    if not callable(target):
        raise ConfigError(f"{where}{reference!r} is not callable", details={"step": step, "option": "type"})
    return target if isinstance(target, StepFunction) else StepFunction(target)


def normalize_result(value: Any, *, step: str) -> Table | None:
    """Convert what a function step returned into a :class:`Table` (or ``None``)."""
    if value is None or isinstance(value, Table):
        return value
    if isinstance(value, WriteResult):
        return None
    if isinstance(value, Mapping):
        if all(isinstance(v, (list, tuple)) for v in value.values()):
            return Table.from_columns({str(k): list(v) for k, v in value.items()})
        raise PipelineError(
            f"step {step!r} returned a mapping that is not a column table", details={"step": step}
        )
    if isinstance(value, (list, tuple)):
        if all(isinstance(row, Mapping) for row in value):
            return Table.from_rows(value)
        raise PipelineError(f"step {step!r} returned a list that does not contain row dictionaries", details={"step": step})
    raise PipelineError(
        f"step {step!r} returned {type(value).__name__}; expected a Table, row dictionaries, a column mapping or None",
        details={"step": step},
    )


class StepHandle:
    """Fluent reference to one step of a pipeline.

    Every configuration method replaces the step inside the pipeline and
    returns the handle, so calls chain.  The chaining methods
    (:meth:`transform`, :meth:`sink` ...) add a new step that consumes this
    one and return the new step's handle.
    """

    __slots__ = ("pipeline", "id")

    def __init__(self, pipeline: Any, step_id: str) -> None:
        self.pipeline = pipeline
        self.id = step_id

    @property
    def step(self) -> Step:
        return self.pipeline.get(self.id)

    def _update(self, **changes: Any) -> "StepHandle":
        self.pipeline.replace_step(self.step.evolve(**changes))
        return self

    def retry(
        self,
        max_attempts: int | RetryPolicy = 3,
        *,
        backoff: str = "exponential",
        delay: float | str = 1.0,
        max_delay: float | str | None = None,
        multiplier: float = 2.0,
        jitter: float = 0.0,
        retry_on: Iterable[str | type] = (),
        give_up_on: Iterable[str | type] = (),
    ) -> "StepHandle":
        """Retry the step; pass a :class:`RetryPolicy` or its settings."""
        if isinstance(max_attempts, RetryPolicy):
            return self._update(retry=max_attempts)
        policy = RetryPolicy(
            max_attempts=max_attempts,
            backoff=backoff,
            delay=delay,  # type: ignore[arg-type]
            max_delay=max_delay,  # type: ignore[arg-type]
            multiplier=multiplier,
            jitter=jitter,
            retry_on=tuple(retry_on),  # type: ignore[arg-type]
            give_up_on=tuple(give_up_on),  # type: ignore[arg-type]
        )
        return self._update(retry=policy)

    def no_retry(self) -> "StepHandle":
        return self._update(retry=RetryPolicy())

    def timeout(self, seconds: float | str | None) -> "StepHandle":
        return self._update(timeout=seconds)

    def when(self, condition: str | None) -> "StepHandle":
        """Run the step only when ``condition`` (over parameters) is true."""
        return self._update(condition=condition)

    def tag(self, *tags: str) -> "StepHandle":
        return self._update(tags=(*self.step.tags, *tags))

    def cached(self, enabled: bool = True) -> "StepHandle":
        return self._update(cache=enabled)

    def describe(self, text: str) -> "StepHandle":
        return self._update(description=text)

    def options(self, **options: Any) -> "StepHandle":
        """Merge component options into the step."""
        return self._update(options={**self.step.options, **options})

    def enable(self, enabled: bool = True) -> "StepHandle":
        return self._update(enabled=enabled)

    def disable(self) -> "StepHandle":
        return self._update(enabled=False)

    # -- chaining -----------------------------------------------------------

    def then(self, kind: str | StepKind, step_id: str, type: str = "", **options: Any) -> "StepHandle":
        """Add a step of ``kind`` reading this step's output."""
        return self.pipeline.add(kind, step_id, type, input=self.id, **options)

    def transform(self, step_id: str, type: str, **options: Any) -> "StepHandle":
        return self.then(StepKind.TRANSFORM, step_id, type, **options)

    def sink(self, step_id: str, type: str, **options: Any) -> "StepHandle":
        return self.then(StepKind.SINK, step_id, type, **options)

    def validate(self, step_id: str, type: str = "validate", **options: Any) -> "StepHandle":
        return self.then(StepKind.VALIDATE, step_id, type, **options)

    def custom(self, step_id: str, function: Callable[..., Any] | str, **options: Any) -> "StepHandle":
        return self.pipeline.custom(step_id, function, input=self.id, **options)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, StepHandle):
            return NotImplemented
        return self.pipeline is other.pipeline and self.id == other.id

    def __hash__(self) -> int:
        return hash((id(self.pipeline), self.id))

    def __repr__(self) -> str:
        try:
            return f"<StepHandle {self.step.label}>"
        except (PipelineError, NotFoundError):
            return f"<StepHandle {self.id} (removed)>"
