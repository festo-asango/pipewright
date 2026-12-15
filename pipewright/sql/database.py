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
