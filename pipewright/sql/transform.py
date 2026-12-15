"""Pipeline transform that runs a SQL query over its input table.

Registered in :data:`pipewright.core.registry.TRANSFORMS` as ``sql``::

    [[steps]]
    name = "top_customers"
    transform = "sql"
    query = "SELECT customer, sum(amount) AS total FROM input GROUP BY customer ORDER BY total DESC LIMIT 10"

The input table is visible under the name given by ``table`` (default
``input``).  Named parameters are taken from ``params`` and, for names not
given there, from the run context's parameters.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.errors import ConfigError, QueryError
from ..core.interfaces import Transform
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Table
from .database import Database
from .executor import unique_names
from .parser import parse
from .statements import Query

__all__ = ["SqlTransform"]


@TRANSFORMS.register("sql")
class SqlTransform(Transform):
    """Transform a table with a SQL query.

    ``query`` must be a ``SELECT``/``WITH``/``VALUES`` query; it is parsed
    when the transform is configured so syntax errors surface early.
    ``params`` holds ``:name`` parameters (a mapping) or ``?`` parameters
    (a sequence).
    """

    name = "sql"

    def __init__(self, query: str, table: str = "input", params: Mapping[str, Any] | Sequence[Any] | None = None) -> None:
        if not isinstance(query, str) or not query.strip():
            raise ConfigError("sql transform requires a non-empty 'query' string", details={"query": query})
        if not isinstance(table, str) or not table.strip():
            raise ConfigError("sql transform option 'table' must be a non-empty string", details={"table": table})
        if params is not None and isinstance(params, (str, bytes)):
            raise ConfigError("sql transform option 'params' must be a mapping or a list", details={"params": params})
        try:
            statement = parse(query)
        except QueryError as exc:
            raise ConfigError(f"invalid SQL in sql transform: {exc.message}", details=exc.details) from exc
        if not isinstance(statement, Query):
            raise ConfigError(
                f"sql transform only accepts queries, not {type(statement).__name__.upper()} statements",
                details={"query": query},
            )
        self.query = query
        self.table = table
        self.params = params

    def _params(self, ctx: Any) -> Mapping[str, Any] | Sequence[Any] | None:
        context_params = getattr(ctx, "params", None)
        if not isinstance(context_params, Mapping) or not context_params:
            return self.params
        if self.params is None:
            return dict(context_params)
        if isinstance(self.params, Mapping):
            return {**context_params, **self.params}
        return self.params

    def apply(self, table: Table, ctx: Any = None) -> Table:
        database = Database({self.table: table})
        return database.query(self.query, self._params(ctx), ctx=ctx)

    def output_schema(self, input_schema: Schema) -> Schema | None:
        """Plan the query against an empty table to predict its columns."""
        database = Database({self.table: Table.empty(input_schema)})
        try:
            plan = database.plan(self.query, self.params)
        except QueryError:
            return None
        columns = plan.columns
        names = unique_names([c.name for c in columns])
        return Schema(Field(name, column.dtype) for name, column in zip(names, columns))

    def describe(self) -> dict[str, Any]:
        return {"type": self.name, "table": self.table, "query": self.query}
