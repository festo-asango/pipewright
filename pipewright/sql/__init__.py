"""In-memory SQL engine over :class:`pipewright.core.Table`::

    from pipewright.sql import query

    result = query(
        "SELECT city, count(*) AS n FROM people WHERE age >= :min GROUP BY city ORDER BY n DESC",
        tables={"people": people},
        params={"min": 18},
    )

The engine has its own lexer, parser, planner, optimizer and executor.  A
:class:`Database` also runs ``CREATE TABLE``, ``INSERT``, ``UPDATE``,
``DELETE``, ``DROP TABLE`` and ``EXPLAIN``.  Importing the package
registers the ``sql`` transform.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..core.table import Table
from . import datefuncs as datefuncs  # registers the date and time functions
from .database import Database
from .explain import render_plan
from .functions import BUILTINS, SqlFunction, sql_function
from .parser import parse, parse_script
from .statements import Statement
from .transform import SqlTransform

__all__ = [
    "BUILTINS",
    "Database",
    "SqlFunction",
    "SqlTransform",
    "Statement",
    "explain",
    "parse",
    "parse_script",
    "query",
    "render_plan",
    "sql_function",
]


def query(sql: str, tables: Mapping[str, Table] | None = None, params: Any = None) -> Table:
    """Run one query over ``tables`` (a mapping of name to table)."""
    return Database(tables).query(sql, params)


def explain(sql: str, tables: Mapping[str, Table] | None = None, params: Any = None) -> str:
    """Describe the optimized plan of ``sql`` over ``tables`` as indented text."""
    return Database(tables).explain(sql, params)
