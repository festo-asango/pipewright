"""The in-memory SQL database.

:class:`Database` holds named :class:`~pipewright.core.table.Table` objects
and runs SQL against them::

    db = Database({"orders": orders})
    db.execute("CREATE TABLE customers (id INT NOT NULL, name TEXT)")
    db.execute("INSERT INTO customers VALUES (1, 'Ada'), (2, 'Grace')")
    totals = db.query("SELECT name, sum(amount) FROM customers JOIN orders ON customer_id = id GROUP BY name")

Tables are immutable, so a running query always sees a consistent snapshot.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping

from ..core.errors import ConfigError, QueryError, suggest
from ..core.schema import Field, Schema
from ..core.table import Table
from ..core.types import DataType
from .ast import Expr
from .dml import execute_statement
from .executor import ExecutionContext, execute_plan, rows_to_table
from .explain import render_plan
from .optimizer import optimize
from .parser import parse, parse_script
from .plan import PlanNode
from .planner import Planner
from .scope import with_hint
from .statements import Explain, Query, Statement

__all__ = ["Database"]


class Database:
    """A named collection of tables queried with SQL.

    ``optimize=False`` executes plans exactly as planned, which is useful
    when debugging the optimizer.
    """

    def __init__(self, tables: Mapping[str, Table] | None = None, *, optimize: bool = True) -> None:
        self._tables: dict[str, Table] = {}
        self._defaults: dict[str, dict[str, Expr]] = {}
        self._lock = threading.RLock()
        self.optimize = optimize
        for name, table in (tables or {}).items():
            self.register(name, table)

    def __repr__(self) -> str:
        return f"<Database tables={self.tables()!r}>"

    # -- catalog ------------------------------------------------------------------

    def _find(self, name: str) -> str | None:
        if name in self._tables:
            return name
        lowered = name.lower()
        matches = [key for key in self._tables if key.lower() == lowered]
        return matches[0] if len(matches) == 1 else None

    def lookup(self, name: str) -> tuple[str, Table]:
        """Return the stored name and table for ``name`` or raise QueryError."""
        with self._lock:
            key = self._find(name)
            if key is None:
                hint = suggest(name, self._tables)
                raise QueryError(with_hint(f"unknown table {name!r}", hint and repr(hint)), details={"table": name})
            return key, self._tables[key]

    def resolve_table(self, name: str) -> tuple[str, Schema]:
        key, table = self.lookup(name)
        return key, table.schema

    def has_table(self, name: str) -> bool:
        with self._lock:
            return self._find(name) is not None

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self.has_table(name)

    def tables(self) -> list[str]:
        """Names of the registered tables, sorted."""
        with self._lock:
            return sorted(self._tables)

    def table(self, name: str) -> Table:
        """The current contents of table ``name``."""
        return self.lookup(name)[1]

    def defaults(self, name: str) -> dict[str, Expr]:
        """Column ``DEFAULT`` expressions declared for ``name`` by ``CREATE TABLE``."""
        key, _ = self.lookup(name)
        return self._defaults.get(key, {})

    def snapshot(self) -> dict[str, Table]:
        """A consistent copy of the name-to-table mapping."""
        with self._lock:
            return dict(self._tables)

    def register(self, name: str, table: Table, *, replace: bool = True) -> None:
        """Add ``table`` under ``name``; replacing an existing table drops its column defaults."""
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("table name must be a non-empty string", details={"name": name})
        if not isinstance(table, Table):
            raise ConfigError(f"cannot register {type(table).__name__} as table {name!r}; expected a Table")
        with self._lock:
            existing = self._find(name)
            if existing is not None:
                if not replace:
                    raise QueryError(f"table {name!r} already exists", details={"table": name})
                self._drop(existing)
            self._tables[name] = table

    def unregister(self, name: str) -> Table:
        """Remove table ``name`` and return it."""
        with self._lock:
            key, table = self.lookup(name)
            self._drop(key)
            return table

    def _drop(self, key: str) -> None:
        self._tables.pop(key, None)
        self._defaults.pop(key, None)

    def store(self, name: str, table: Table, defaults: dict[str, Expr] | None = None) -> None:
        """Replace the contents of ``name``; ``defaults`` replaces its column defaults.

        Used by the statement executor; ``defaults=None`` keeps the current ones.
        """
        with self._lock:
            key = self._find(name) or name
            self._tables[key] = table
            if defaults is not None:
                self._defaults[key] = defaults

    # -- queries ------------------------------------------------------------------

    def plan(self, sql: str, params: Any = None, *, optimized: bool | None = None) -> PlanNode:
        """Plan a query without running it."""
        statement = parse(sql)
        if isinstance(statement, Explain):
            statement = statement.statement
        if not isinstance(statement, Query):
            raise QueryError(f"only queries can be planned, not {type(statement).__name__.upper()}", source=sql, position=statement.pos)
        return self._plan(statement, sql, params, self.optimize if optimized is None else optimized)
