"""Recursive-descent parser for SQL statements.

Handles queries (``WITH``, ``SELECT``, ``VALUES``, set operations, ``ORDER
BY``, ``LIMIT``/``OFFSET``), ``INSERT``, ``UPDATE``, ``DELETE``, ``CREATE
TABLE [IF NOT EXISTS]`` (column list or ``AS query``), ``DROP TABLE [IF
EXISTS]`` and ``EXPLAIN``.  ``INTERSECT`` binds tighter than ``UNION`` and
``EXCEPT``, as in the SQL standard.  Use :func:`parse` for one statement
and :func:`parse_script` for statements separated by semicolons.
"""

from __future__ import annotations

from ..core.errors import QueryError
from .ast import Expr, SortItem, Star
from .expr_parser import ExpressionParser
from .lexer import TokenType
from .statements import (
    ColumnDef,
    CommonTableExpr,
    CreateTable,
    Delete,
    DropTable,
    Explain,
    FromItem,
    Insert,
    JoinRef,
    Query,
    QueryBody,
    Select,
    SelectItem,
    SetOperation,
    Statement,
    SubqueryRef,
    TableRef,
    Update,
    Values,
)

__all__ = ["Parser", "parse", "parse_script"]

_JOIN_START = ("JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS")


class Parser(ExpressionParser):
    """Parser for complete statements."""

    def parse_script(self) -> list[Statement]:
        """Parse statements separated by ``;`` until the end of input."""
        statements: list[Statement] = []
        while True:
            while self.accept_op(";"):
                pass
            if self.current.type is TokenType.EOF:
                return statements
            statements.append(self.parse_statement())
            if self.current.type is not TokenType.EOF and not self.at_op(";"):
                self.unexpected("';' or end of input")

    def parse_statement(self) -> Statement:
        token = self.current
        if self.at_query_start() or self.at_op("("):
            return self.parse_query()
        if token.is_keyword("INSERT"):
            return self._parse_insert()
        if token.is_keyword("UPDATE"):
            return self._parse_update()
        if token.is_keyword("DELETE"):
            return self._parse_delete()
        if token.is_keyword("CREATE"):
            return self._parse_create()
        if token.is_keyword("DROP"):
            return self._parse_drop()
        if token.is_keyword("EXPLAIN"):
            self.advance()
            if not (self.at_query_start() or self.at_op("(")):
                self.unexpected("a query after EXPLAIN")
            return Explain(self.parse_query(), pos=token.pos)
        self.unexpected("a statement (SELECT, WITH, VALUES, INSERT, UPDATE, DELETE, CREATE, DROP or EXPLAIN)")

    # -- queries --------------------------------------------------------------
