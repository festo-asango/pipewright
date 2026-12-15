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


class Catalog(Protocol):
    """Source of table schemas for planning."""

    def resolve_table(self, name: str) -> tuple[str, Schema]:
        """Return the canonical table name and its schema, or raise QueryError."""


class Planner:
    """Plan queries against a catalog with optional parameter values.

    ``params`` is a mapping for ``:name`` parameters or a sequence for
    positional ``?`` parameters.  ``sql`` is the source text, used to point
    error messages at the offending position.
    """

    def __init__(self, catalog: Catalog, *, sql: str | None = None, params: Any = None) -> None:
        self.catalog = catalog
        self.sql = sql
        self.params = params
        self._cte_frames: list[dict[str, CommonTableExpr]] = []

    def error(self, message: str, node: Any = None) -> QueryError:
        position = getattr(node, "pos", None)
        return QueryError(message, source=self.sql, position=position if position != -1 else None)

    # -- helpers used by binders ---------------------------------------------------

    def parameter(self, node: Parameter) -> Literal:
        """Substitute a parameter by its value."""
        params = self.params
        if node.name is not None:
            if not isinstance(params, Mapping):
                raise self.error(f"named parameter :{node.name} needs parameters given as a mapping", node)
            if node.name not in params:
                raise self.error(f"no value supplied for parameter :{node.name}", node)
            value = params[node.name]
        else:
            if params is None or isinstance(params, (Mapping, str, bytes)):
                raise self.error("positional parameter ? needs parameters given as a sequence", node)
            assert node.index is not None
            if node.index >= len(params):
                raise self.error(f"no value supplied for positional parameter {node.index + 1}", node)
            value = params[node.index]
        return Literal(value, type_of(value), pos=node.pos)
