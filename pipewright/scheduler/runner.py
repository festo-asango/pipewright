"""Running job targets: target resolution, inline and thread-pool runners.

A job's ``target`` string is resolved to a callable when the job runs:

* a name registered in :data:`TARGETS` (``@TARGETS.register("refresh")``)
* ``"package.module:function"`` or ``"package.module:Class.method"``
* ``"package.module.function"``

The callable receives the job's ``params`` as keyword arguments, plus a
:class:`~pipewright.core.context.RunContext` as ``ctx`` (or ``context``) if
its signature asks for one.  The context's cancel token is triggered when the
job's timeout expires, so long-running targets can stop cooperatively by
calling ``ctx.check_cancelled()``.
"""

from __future__ import annotations

import abc
import collections
import concurrent.futures
import dataclasses
import importlib
import inspect
import logging
import threading
import traceback
from typing import Any, Callable

from ..core.context import RunContext
from ..core.errors import Cancelled, NotFoundError, SchedulerError
from ..core.registry import Registry
from .clock import Clock, SystemClock
from .history import ExecutionRecord
from .jobs import Job, RunStatus

log = logging.getLogger(__name__)

#: Callables that jobs can reference by name.
TARGETS: Registry[Callable[..., Any]] = Registry("job target")

_CONTEXT_PARAMS = ("ctx", "context")


def resolve_target(reference: str) -> Callable[..., Any]:
    """Turn a target reference into a callable, with precise errors."""
    if reference in TARGETS:
        return TARGETS.get(reference)
    module_name, separator, attribute = reference.partition(":")
    if not separator:
        if "." not in reference:
            raise NotFoundError("job target", reference, TARGETS.names())
        module_name, _, attribute = reference.rpartition(".")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise SchedulerError(
            f"cannot import module {module_name!r} for job target {reference!r}: {exc}",
            details={"target": reference},
        ) from exc
    obj: Any = module
    for part in attribute.split("."):
        try:
            obj = getattr(obj, part)
        except AttributeError:
            raise SchedulerError(
                f"module {module_name!r} has no attribute {attribute!r} (job target {reference!r})",
                details={"target": reference},
            ) from None
    if not callable(obj):
        raise SchedulerError(
            f"job target {reference!r} is a {type(obj).__name__}, not a callable", details={"target": reference}
        )
    return obj


def context_parameter(fn: Callable[..., Any]) -> str | None:
    """Name of the parameter through which ``fn`` accepts a run context."""
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return None
    for name in _CONTEXT_PARAMS:
        if name in parameters:
            return name
    return None


def call_target(job: Job, ctx: RunContext) -> Any:
    """Resolve and invoke ``job.target`` with the job parameters."""
    fn = resolve_target(job.target)
    kwargs = dict(ctx.params)
    context_name = context_parameter(fn)
    if context_name is not None:
        kwargs[context_name] = ctx
    return fn(**kwargs)


@dataclasses.dataclass
class Execution:
    """Everything a runner needs to perform one run."""

    job: Job
    record: ExecutionRecord
    ctx: RunContext
    on_start: Callable[["Execution"], None] | None = None
    on_finish: Callable[["Execution"], None] | None = None
    timed_out: bool = False

    def expire(self) -> None:
        """Mark the run as timed out and ask the target to stop."""
        self.timed_out = True
        self.ctx.cancel_token.cancel(f"job {self.job.id!r} exceeded its {self.job.timeout:g}s timeout")
