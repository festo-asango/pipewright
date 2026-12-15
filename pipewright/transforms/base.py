"""Base classes and option helpers shared by every table transform.

:class:`TableTransform` and :class:`MultiTableTransform` wrap the abstract
core interfaces with the behaviour every concrete transform needs: input type
checks, cooperative cancellation and row-count metrics recorded on the
:class:`~pipewright.core.context.RunContext` when one is supplied.  Concrete
classes implement :meth:`TableTransform.process` (or
:meth:`MultiTableTransform.process_many`) instead of ``apply``.
"""

from __future__ import annotations

import abc
import time
from typing import Any, ClassVar, Iterable, Mapping

from ..core.errors import TransformError, TypeCoercionError
from ..core.interfaces import MultiInputTransform, Transform
from ..core.schema import Schema
from ..core.table import Row, Table
from ..core.types import DataType, infer_type


def check_cancelled(ctx: Any) -> None:
    """Raise :class:`~pipewright.core.errors.Cancelled` if the run was cancelled."""
    check = getattr(ctx, "check_cancelled", None)
    if callable(check):
        check()


def record_metrics(ctx: Any, label: str, rows_in: Mapping[str, int], rows_out: int, seconds: float) -> None:
    """Record row counts and timing for one transform invocation.

    Counters are named ``transform.<label>.rows_in`` / ``rows_out`` /
    ``calls``; multi-input transforms additionally get one
    ``rows_in.<input>`` counter per input.  Does nothing without a context.
    """
    metrics = getattr(ctx, "metrics", None)
    if metrics is None:
        return
    prefix = f"transform.{label}"
    metrics.incr(f"{prefix}.calls")
    metrics.incr(f"{prefix}.rows_in", sum(rows_in.values()))
    if len(rows_in) > 1:
        for name, count in rows_in.items():
            metrics.incr(f"{prefix}.rows_in.{name}", count)
    metrics.incr(f"{prefix}.rows_out", rows_out)
    metrics.observe(f"{prefix}.seconds", seconds)


def incr_metric(ctx: Any, name: str, amount: float = 1) -> None:
    """Increment an arbitrary counter if a context with metrics is present."""
    metrics = getattr(ctx, "metrics", None)
    if metrics is not None and amount:
        metrics.incr(name, amount)


class _Describable:
    """Mixin rendering constructor options for :meth:`describe`."""

    name: ClassVar[str]

    @property
    def label(self) -> str:
        """Registered name, or the class name for unregistered subclasses."""
        return self.name or type(self).__name__

    def describe(self) -> dict[str, Any]:
        """Type name plus the options this instance was configured with."""
        required, optional = self.option_names()  # type: ignore[attr-defined]
        options: dict[str, Any] = {}
        for option in (*required, *optional):
            if hasattr(self, option):
                options[option] = _describe_value(getattr(self, option))
        return {"type": self.label, "options": options}
