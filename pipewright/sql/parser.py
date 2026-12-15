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

    def parse_query(self) -> Query:
        start = self.current
        ctes: tuple[CommonTableExpr, ...] = ()
        if self.accept_keyword("WITH"):
            ctes = self._parse_ctes()
        body = self._parse_set_expression()
        order_by: tuple[SortItem, ...] = ()
        if self.accept_keyword("ORDER"):
            self.expect_keyword("BY")
            order_by = self.parse_sort_items()
        limit, offset = self._parse_limit_offset()
        if isinstance(body, Query) and not ctes and not order_by and limit is None and offset is None:
            return body
        return Query(body, order_by, limit, offset, ctes, pos=start.pos)

    def _parse_ctes(self) -> tuple[CommonTableExpr, ...]:
        if self.at_word("RECURSIVE"):
            self.error("recursive common table expressions are not supported")
        ctes = []
        names: set[str] = set()
        while True:
            token = self.current
            name = self.expect_identifier("a common table expression name")
            if name.lower() in names:
                self.error(f"common table expression {name!r} is defined more than once", token)
            names.add(name.lower())
            columns: tuple[str, ...] = ()
            if self.at_op("("):
                columns = self._parse_name_list()
            self.expect_keyword("AS")
            self.expect_op("(")
            query = self.parse_query()
            self.expect_op(")")
            ctes.append(CommonTableExpr(name, query, columns, pos=token.pos))
            if not self.accept_op(","):
                return tuple(ctes)

    def _parse_limit_offset(self) -> tuple[Expr | None, Expr | None]:
        limit = offset = None
        seen_limit = seen_offset = False
        while True:
            if not seen_limit and self.accept_keyword("LIMIT"):
                seen_limit = True
                if not self.accept_keyword("ALL"):
                    limit = self.parse_expr()
            elif not seen_offset and self.accept_keyword("OFFSET"):
                seen_offset = True
                offset = self.parse_expr()
                self.accept_word("ROW", "ROWS")
            else:
                return limit, offset

    def _parse_set_expression(self) -> QueryBody:
        left = self._parse_set_term()
        while token := self.accept_keyword("UNION", "EXCEPT"):
            all_rows = self._parse_set_quantifier()
            right = self._parse_set_term()
            left = SetOperation(token.value.lower(), left, right, all_rows, pos=token.pos)
        return left

    def _parse_set_term(self) -> QueryBody:
        left = self._parse_set_primary()
        while token := self.accept_keyword("INTERSECT"):
            all_rows = self._parse_set_quantifier()
            right = self._parse_set_primary()
            left = SetOperation("intersect", left, right, all_rows, pos=token.pos)
        return left

    def _parse_set_quantifier(self) -> bool:
        if self.accept_keyword("ALL"):
            return True
        self.accept_keyword("DISTINCT")
        return False

    def _parse_set_primary(self) -> QueryBody:
        if self.at_keyword("SELECT"):
            return self._parse_select()
        if self.at_keyword("VALUES"):
            return self._parse_values()
        if self.at_op("("):
            self.advance()
            query = self.parse_query()
            self.expect_op(")")
            return query.body if query.is_simple else query
        if self.at_keyword("WITH"):
            self.error("WITH is only allowed at the start of a query")
        self.unexpected("SELECT, VALUES or '('")

    def _parse_values(self) -> Values:
        start = self.expect_keyword("VALUES")
        rows = []
        while True:
            self.expect_op("(")
            rows.append(self.parse_expr_list())
            self.expect_op(")")
            if not self.accept_op(","):
                break
        width = len(rows[0])
        for row in rows:
            if len(row) != width:
                self.error(f"VALUES rows must all have {width} column(s)", start)
        return Values(tuple(rows), pos=start.pos)

    def _parse_select(self) -> Select:
        start = self.expect_keyword("SELECT")
        distinct = False
        if self.accept_keyword("DISTINCT"):
            distinct = True
            if self.at_keyword("ON"):
                self.error("DISTINCT ON is not supported")
        else:
            self.accept_keyword("ALL")
        items = [self._parse_select_item()]
        while self.accept_op(","):
            items.append(self._parse_select_item())
        from_item = None
        if self.accept_keyword("FROM"):
            from_item = self._parse_from_list()
        where = self.parse_expr() if self.accept_keyword("WHERE") else None
        group_by: tuple[Expr, ...] = ()
        if self.accept_keyword("GROUP"):
            self.expect_keyword("BY")
            group_by = self.parse_expr_list()
        having = self.parse_expr() if self.accept_keyword("HAVING") else None
        return Select(tuple(items), from_item, where, group_by, having, distinct, pos=start.pos)

    def _parse_select_item(self) -> SelectItem:
        token = self.current
        if self.accept_op("*"):
            return SelectItem(Star(pos=token.pos), pos=token.pos)
        expr = self.parse_expr()
        alias = self._parse_alias()
        return SelectItem(expr, alias, pos=token.pos)
