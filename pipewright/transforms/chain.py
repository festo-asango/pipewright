"""Composing transforms into a sequence."""

from __future__ import annotations

from typing import Any, Iterator, Sequence

from ..core.errors import PipewrightError, TransformError
from ..core.interfaces import MultiInputTransform, Transform
from ..core.registry import TRANSFORMS
from ..core.schema import Schema
from ..core.table import Table
from .base import TableTransform, check_cancelled
from .factory import build_transform


@TRANSFORMS.register("chain", aliases=("sequence",))
class Chain(TableTransform):
    """Apply several single-input transforms one after another.

    ``steps`` may mix transform instances, config mappings
    (``{"type": "filter", "where": ...}``) and bare type names.  Errors
    raised by a step get ``step`` (position) and ``step_type`` details.

    Options:
        steps: the transforms, in order.
        stop_when_empty: skip the remaining steps once a step returns no rows.
    """

    name = "chain"

    def __init__(self, steps: Sequence[Any], stop_when_empty: bool = False) -> None:
        if isinstance(steps, (str, dict)) or not steps:
            raise TransformError("chain needs a non-empty list of steps")
        built: list[Transform] = []
        for position, spec in enumerate(steps):
            try:
                transform = build_transform(spec)
            except PipewrightError as exc:
                raise exc.with_details(step=position)
            if isinstance(transform, MultiInputTransform):
                raise TransformError(
                    f"chain step {position} ({transform.name or type(transform).__name__}) needs several inputs",
                    details={"step": position},
                )
            built.append(transform)
        self.steps = built
        self.stop_when_empty = bool(stop_when_empty)

    def __len__(self) -> int:
        return len(self.steps)

    def __iter__(self) -> Iterator[Transform]:
        return iter(self.steps)

    def then(self, step: Any) -> "Chain":
        """A new chain with ``step`` appended."""
        return Chain([*self.steps, step], stop_when_empty=self.stop_when_empty)

    def process(self, table: Table, ctx: Any = None) -> Table:
        current = table
        for position, step in enumerate(self.steps):
            if self.stop_when_empty and not current:
                break
            check_cancelled(ctx)
            try:
                current = step.apply(current, ctx)
            except PipewrightError as exc:
                if "step" not in exc.details:
                    exc.with_details(step=position, step_type=step.name or type(step).__name__)
                raise
        return current

    def output_schema(self, input_schema: Schema) -> Schema | None:
        schema: Schema | None = input_schema
        for step in self.steps:
            if schema is None:
                return None
            schema = step.output_schema(schema)
        return schema

    def describe(self) -> dict[str, Any]:
        return {
            "type": self.label,
            "options": {"stop_when_empty": self.stop_when_empty},
            "steps": [step.describe() for step in self.steps],
        }
