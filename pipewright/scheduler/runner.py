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


class Runner(abc.ABC):
    """Executes :class:`Execution` objects and reports through callbacks."""

    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or SystemClock()
        self._active: collections.Counter[str] = collections.Counter()
        self._lock = threading.Lock()

    @abc.abstractmethod
    def submit(self, execution: Execution) -> None:
        """Start (or queue) ``execution``."""

    def shutdown(self, wait: bool = True) -> None:
        """Release resources; with ``wait`` block until running work ends."""

    def active(self, job_id: str | None = None) -> int:
        """Number of executions currently running (for one job or all)."""
        with self._lock:
            return self._active[job_id] if job_id is not None else sum(self._active.values())

    @staticmethod
    def _notify(callback: Callable[[Execution], None] | None, execution: Execution) -> None:
        if callback is None:
            return
        try:
            callback(execution)
        except Exception:  # noqa: BLE001 - a broken listener must not kill the worker
            log.exception("scheduler callback failed for job %r", execution.job.id)

    def _run(self, execution: Execution) -> None:
        job, record = execution.job, execution.record
        with self._lock:
            self._active[job.id] += 1
        record.started_at = self.clock.now()
        record.status = RunStatus.RUNNING
        started = self.clock.monotonic()
        self._notify(execution.on_start, execution)
        status, error = RunStatus.SUCCESS, None
        try:
            execution.ctx.check_cancelled()
            record.result = call_target(job, execution.ctx)
        except Cancelled as exc:
            status = RunStatus.TIMEOUT if execution.timed_out else RunStatus.CANCELLED
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 - every target failure becomes a failed run
            status = RunStatus.TIMEOUT if execution.timed_out else RunStatus.FAILED
            error = f"{type(exc).__name__}: {exc}"
            record.details["traceback"] = traceback.format_exc(limit=20)
        elapsed = self.clock.monotonic() - started
        if status is RunStatus.SUCCESS and job.timeout is not None and (execution.timed_out or elapsed > job.timeout):
            status = RunStatus.TIMEOUT
            error = f"run took {elapsed:.3f}s, exceeding the {job.timeout:g}s timeout"
        record.finished_at = self.clock.now()
        record.status = status
        record.error = error
        with self._lock:
            self._active[job.id] -= 1
            if self._active[job.id] <= 0:
                del self._active[job.id]
        self._notify(execution.on_finish, execution)


class InlineRunner(Runner):
    """Runs targets synchronously in the calling thread.

    Deterministic and ideal with a :class:`~pipewright.scheduler.clock.FakeClock`:
    a timeout is detected (not enforced) by comparing clock readings.
    """

    def submit(self, execution: Execution) -> None:
        self._run(execution)
