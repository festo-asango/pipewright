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
