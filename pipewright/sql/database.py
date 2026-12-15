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
