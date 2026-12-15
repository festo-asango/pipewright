"""Execution of logical plans over in-memory tables.

:func:`build_operator` turns each plan node into an :class:`Operator` whose
expressions are compiled once; :meth:`Operator.rows` produces the node's
rows as a list of tuples and may be called repeatedly (correlated
subqueries re-run their operator tree for every outer row).

Joins use a hash join when the condition contains equality keys between the
two sides and a nested-loop join otherwise.  Grouping uses the accumulators
registered in :data:`pipewright.core.registry.AGGREGATES`.
"""

from __future__ import annotations

import abc
import operator
from collections import Counter
from typing import Any, Callable, Mapping

from ..core.aggregates import Accumulator, make_accumulator
from ..core.errors import QueryError
from ..core.schema import Field, Schema
from ..core.table import Table, hashable
from ..core.types import DataType, infer_type, is_null
from .ast import InputRef, conjunction
from .compiler import Compiled, compile_expr, compile_predicate
from .joins import hash_join, nested_loop_join, split_join_condition
from .plan import (
    Aggregate,
    Distinct,
    Filter,
    Join,
    Limit,
    PlanColumn,
    PlanNode,
    Project,
    Scan,
    SetOperation,
    Sort,
    Values,
    Window,
)
from .values import sort_rows
from .windows import WindowEvaluator

__all__ = ["ExecutionContext", "Operator", "build_operator", "execute_plan", "rows_to_table"]

Row = tuple[Any, ...]
