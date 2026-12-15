"""Translation of parsed queries into logical plans.

The planner resolves tables through a :class:`Catalog`, binds expressions
and assembles a ``SELECT`` in logical evaluation order: FROM/JOIN, WHERE,
GROUP BY, HAVING, window functions, ORDER BY, select list, DISTINCT and
LIMIT.  Sorting before the final projection lets ``ORDER BY`` use columns
that are not selected; with ``SELECT DISTINCT`` the sort keys must be
selected and sorting happens after duplicate elimination.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence

from ..core.errors import QueryError
from ..core.schema import Schema
from ..core.types import DataType, type_of
from .ast import (
    BinaryOp,
    ColumnRef,
    Expr,
    FunctionCall,
    InputRef,
    Literal,
    Node,
    OuterRef,
    Parameter,
    SortItem,
    Star,
    SubqueryExpr,
    conjunction,
    shift_inputs,
)
from .binder import Binder, GroupedBinder, contains_aggregate, window_calls
from .compiler import evaluate_constant
from .executor import ExecutionContext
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
from .scope import Scope, ScopeColumn
from .sqltypes import common_type, infer_type
from .statements import (
    CommonTableExpr,
    FromItem,
    JoinRef,
    Query,
    QueryBody,
    Select,
    SetOperation as SetOperationStmt,
    SubqueryRef,
    TableRef,
    Values as ValuesStmt,
)

__all__ = ["Catalog", "Planner"]
