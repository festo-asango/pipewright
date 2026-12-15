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
