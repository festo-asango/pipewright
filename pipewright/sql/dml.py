"""Execution of data definition and manipulation statements.

``CREATE TABLE``, ``DROP TABLE``, ``INSERT``, ``UPDATE`` and ``DELETE`` are
executed against a :class:`~pipewright.sql.database.Database`.  Tables stay
immutable: every statement builds and validates a complete new
:class:`Table` and only then swaps it in, so a failing statement leaves the
database unchanged.

Columns created with ``CREATE TABLE`` may declare ``NOT NULL`` (stored in
the schema and enforced on every ``INSERT`` and ``UPDATE``) and ``DEFAULT``
expressions, evaluated for columns an ``INSERT`` leaves out.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..core.errors import QueryError, TypeCoercionError
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import is_null
from .ast import Expr
from .compiler import compile_expr, compile_predicate
from .executor import ExecutionContext, execute_plan, rows_to_table
from .functions import is_volatile
from .optimizer import optimize
from .plan import PlanNode
from .planner import Planner
from .scope import Scope, ScopeColumn
from .statements import CreateTable, Delete, DropTable, Insert, Query, Statement, Update

if TYPE_CHECKING:
    from .database import Database

__all__ = ["execute_statement"]


class _Runner:
    """Executes one statement; holds what the statement-specific methods share."""

    def __init__(self, db: "Database", sql: str | None, params: Any, run_context: Any) -> None:
        self.db = db
        self.sql = sql
        self.params = params
        self.run_context = run_context
        self.planner = Planner(db, sql=sql, params=params)

    def error(self, message: str, statement: Statement | None = None) -> QueryError:
        position = statement.pos if statement is not None and statement.pos >= 0 else None
        return QueryError(message, source=self.sql, position=position)

    def plan(self, query: Query) -> PlanNode:
        plan = self.planner.plan_query(query)
        return optimize(plan) if self.db.optimize else plan

    def context(self) -> ExecutionContext:
        return ExecutionContext(self.db.snapshot(), run_context=self.run_context)

    def coerce(self, field: Field, value: Any, table: str) -> Any:
        try:
            return field.coerce(value)
        except TypeCoercionError as exc:
            if value is None or is_null(value):
                raise QueryError(f"null value in column {field.name!r} of table {table!r} violates its NOT NULL constraint") from None
            raise QueryError(f"invalid value for column {field.name!r} of table {table!r}: {exc.message}") from None

    def table_scope(self, name: str, alias: str | None, schema: Schema) -> Scope:
        qualifier = alias or name
        return Scope([ScopeColumn(f.name, qualifier, f.dtype) for f in schema], None, source=self.sql)

    # -- statements -----------------------------------------------------------------

    def create(self, statement: CreateTable) -> int:
        if self.db.has_table(statement.name):
            if statement.if_not_exists:
                return 0
            raise self.error(f"table {statement.name!r} already exists", statement)
        if statement.query is not None:
            plan = self.plan(statement.query)
            table = rows_to_table(plan.columns, execute_plan(plan, self.context()))
            self.db.store(statement.name, table, {})
            return table.num_rows
        fields = [Field(c.name, c.dtype, nullable=not c.not_null) for c in statement.columns]
        schema = Schema(fields)
        defaults: dict[str, Expr] = {}
        empty = Scope([], None, source=self.sql)
        for column in statement.columns:
            if column.default is not None:
                default = self.planner.bind(column.default, empty, "DEFAULT expressions")
                if not is_volatile(default):
                    # Validate constant defaults against the column type right away.
                    value = compile_expr(default, ExecutionContext())(())
                    self.coerce(schema.field(column.name), value, statement.name)
                defaults[column.name] = default
        self.db.store(statement.name, Table(schema, [], validate=False), defaults)
        return 0

    def drop(self, statement: DropTable) -> int:
        for name in statement.names:
            if not self.db.has_table(name):
                if statement.if_exists:
                    continue
                raise self.error(f"table {name!r} does not exist", statement)
            self.db.unregister(name)
        return 0

    def insert(self, statement: Insert) -> int:
        name, table = self.db.lookup(statement.table)
        schema = table.schema
        columns = list(statement.columns) or schema.names
        for column in columns:
            if column not in schema:
                raise self.error(f"table {name!r} has no column {column!r}", statement)
        if len(set(columns)) != len(columns):
            raise self.error("a column is listed more than once in INSERT", statement)
        plan = self.plan(statement.source)
        if plan.width != len(columns):
            raise self.error(
                f"INSERT into {name!r} has {plan.width} value(s) per row for {len(columns)} column(s)",
                statement,
            )
        ctx = self.context()
        values = execute_plan(plan, ctx)
        defaults = {
            column: compile_expr(expr, ctx) for column, expr in self.db.defaults(name).items() if column not in columns
        }
        positions = {column: i for i, column in enumerate(columns)}
        new_rows = []
        for row in values:
            record = {}
            for field in schema:
                if field.name in positions:
                    value = row[positions[field.name]]
                elif field.name in defaults:
                    value = defaults[field.name](())
                else:
                    value = None
                record[field.name] = self.coerce(field, value, name)
            new_rows.append(record)
        self.db.store(name, Table(schema, [*table.rows, *new_rows], validate=False))
        return len(new_rows)

    def update(self, statement: Update) -> int:
        name, table = self.db.lookup(statement.table)
        schema = table.schema
        scope = self.table_scope(name, statement.alias, schema)
        ctx = self.context()
        assignments = []
        for column, expr in statement.assignments:
            if column not in schema:
                raise self.error(f"table {name!r} has no column {column!r}", statement)
            bound = self.planner.bind(expr, scope, "UPDATE")
            assignments.append((schema.field(column), compile_expr(bound, ctx)))
        where = None
        if statement.where is not None:
            where = compile_predicate(self.planner.bind(statement.where, scope, "WHERE"), ctx)
        names = schema.names
        changed = 0
        rows = []
        for record in table.rows:
            values = tuple(record[n] for n in names)
            if where is not None and not where(values):
                rows.append(record)
                continue
            updated = dict(record)
            for field, fn in assignments:
                updated[field.name] = self.coerce(field, fn(values), name)
            rows.append(updated)
            changed += 1
        self.db.store(name, Table(schema, rows, validate=False))
        return changed

    def delete(self, statement: Delete) -> int:
        name, table = self.db.lookup(statement.table)
        if statement.where is None:
            self.db.store(name, Table(table.schema, [], validate=False))
            return table.num_rows
        scope = self.table_scope(name, statement.alias, table.schema)
        where = compile_predicate(self.planner.bind(statement.where, scope, "WHERE"), self.context())
        names = table.schema.names
        kept = [record for record in table.rows if not where(tuple(record[n] for n in names))]
        self.db.store(name, Table(table.schema, kept, validate=False))
        return table.num_rows - len(kept)


def execute_statement(db: "Database", statement: Statement, *, sql: str | None = None, params: Any = None, run_context: Any = None) -> int:
    """Execute a DDL or DML statement and return the number of affected rows."""
    runner = _Runner(db, sql, params, run_context)
    if isinstance(statement, CreateTable):
        return runner.create(statement)
    if isinstance(statement, DropTable):
        return runner.drop(statement)
    if isinstance(statement, Insert):
        return runner.insert(statement)
    if isinstance(statement, Update):
        return runner.update(statement)
    if isinstance(statement, Delete):
        return runner.delete(statement)
    raise QueryError(f"{type(statement).__name__} is not a data definition or manipulation statement")
