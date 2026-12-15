"""Execution planning: what will run, in which order, and what is skipped.

:func:`plan_pipeline` resolves parameters, orders the steps, applies the
selection, evaluates run conditions and decides for every step whether it
will **run**, be **skipped** (with the reason) or **reuse** an output that
already exists (a checkpoint of an earlier attempt or a table supplied by
the caller).  Skipping propagates: a step whose input is skipped is skipped
too.  :meth:`ExecutionPlan.describe` renders the plan for dry runs.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Iterable, Mapping

from ..core.errors import PipelineError
from .conditions import evaluate_condition
from .dag import DAG
from .model import Pipeline
from .params import mask_params
from .retry import RetryPolicy
from .selection import Selection, select_steps
from .step import Step

RUN = "run"
SKIP = "skip"
REUSE = "reuse"

NOT_SELECTED = "not selected"
DISABLED = "disabled"
FROM_CHECKPOINT = "completed in an earlier attempt"
PROVIDED = "output supplied by the caller"


@dataclasses.dataclass(frozen=True)
class PlannedStep:
    """The plan for one step."""

    id: str
    kind: str
    component: str
    action: str
    reason: str | None = None
    level: int | None = None
    upstream: tuple[str, ...] = ()
    cache: bool = False
    retry: RetryPolicy | None = None
    timeout: float | None = None
    condition: str | None = None
    tags: tuple[str, ...] = ()

    @property
    def will_run(self) -> bool:
        return self.action == RUN

    @property
    def skipped(self) -> bool:
        return self.action == SKIP

    @property
    def reused(self) -> bool:
        return self.action == REUSE

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "component": self.component,
            "action": self.action,
            "upstream": list(self.upstream),
        }
        if self.reason:
            data["reason"] = self.reason
        if self.level is not None:
            data["level"] = self.level
        if self.cache:
            data["cache"] = True
        if self.retry is not None and self.retry.enabled:
            data["retry"] = self.retry.to_dict()
        if self.timeout is not None:
            data["timeout"] = self.timeout
        if self.condition:
            data["condition"] = self.condition
        if self.tags:
            data["tags"] = list(self.tags)
        return data
