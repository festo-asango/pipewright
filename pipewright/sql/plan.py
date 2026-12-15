"""Logical query plan.

A plan is a tree of immutable :class:`PlanNode` dataclasses.  Each node
produces rows as tuples described by :attr:`PlanNode.columns`; expressions
inside a node are bound, i.e. they address input positions through
:class:`~pipewright.sql.ast.InputRef`.  ``Join`` outputs the left columns
followed by the right ones, ``Aggregate`` the group keys followed by the
aggregate results and ``Window`` its input followed by one column per
window function.  The generic helpers :meth:`PlanNode.inputs`,
:meth:`PlanNode.with_inputs` and :func:`map_expressions` let the optimizer
and the explainer treat every node uniformly.
"""

from __future__ import annotations

import abc
import dataclasses
from typing import Any, Callable, Iterator

from ..core.types import DataType
from .ast import AggregateCall, Expr, InputRef, Node, OuterRef, SortItem, SubqueryExpr, WindowCall
from .joins import split_join_condition
from .lexer import quote_identifier
from .sqltypes import common_type, infer_type



@dataclasses.dataclass(frozen=True)
class PlanColumn:
    """Description of one output position of a plan node."""

    name: str
    dtype: DataType = DataType.ANY
    table: str | None = None

    def qualified(self) -> str:
        name = quote_identifier(self.name)
        return f"{quote_identifier(self.table)}.{name}" if self.table else name


@dataclasses.dataclass(frozen=True)
class PlanNode(abc.ABC):
    """Base class of logical plan operators."""

    @property
    @abc.abstractmethod
    def columns(self) -> tuple[PlanColumn, ...]:
        """Output columns, one per tuple position."""

    @property
    def width(self) -> int:
        return len(self.columns)

    @abc.abstractmethod
    def describe(self) -> str:
        """One-line description used by EXPLAIN."""

    def inputs(self) -> tuple["PlanNode", ...]:
        return tuple(getattr(self, f.name) for f in dataclasses.fields(self) if isinstance(getattr(self, f.name), PlanNode))

    def with_inputs(self, *inputs: "PlanNode") -> "PlanNode":
        names = [f.name for f in dataclasses.fields(self) if isinstance(getattr(self, f.name), PlanNode)]
        if len(names) != len(inputs):
            raise ValueError(f"{type(self).__name__} takes {len(names)} input(s), got {len(inputs)}")
        return dataclasses.replace(self, **dict(zip(names, inputs)))

    def expressions(self) -> Iterator[Node]:
        """Top-level expression nodes held by this operator."""
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if isinstance(value, Node):
                yield value
            elif isinstance(value, tuple):
                for item in value:
                    if isinstance(item, Node):
                        yield item
                    elif isinstance(item, tuple):
                        yield from (v for v in item if isinstance(v, Node))
