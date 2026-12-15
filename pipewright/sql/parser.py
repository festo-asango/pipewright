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

    def _parse_alias(self) -> str | None:
        if self.accept_keyword("AS"):
            if self.current.type is TokenType.STRING:
                return self.advance().value
            return self.expect_identifier("an alias")
        if self.current.type is TokenType.IDENT:
            return self.advance().value
        return None

    def _parse_name_list(self) -> tuple[str, ...]:
        self.expect_op("(")
        names = [self.expect_identifier("a column name")]
        while self.accept_op(","):
            names.append(self.expect_identifier("a column name"))
        self.expect_op(")")
        return tuple(names)

    # -- FROM clause ----------------------------------------------------------

    def _parse_from_list(self) -> FromItem:
        item = self._parse_joined_item()
        while token := self.accept_op(","):
            item = JoinRef(item, self._parse_joined_item(), "cross", pos=token.pos)
        return item

    def _parse_joined_item(self) -> FromItem:
        left = self._parse_table_primary()
        while self.at_keyword(*_JOIN_START):
            left = self._parse_join(left)
        return left

    def _parse_join(self, left: FromItem) -> FromItem:
        start = self.current
        kind = "inner"
        if self.accept_keyword("CROSS"):
            kind = "cross"
        elif token := self.accept_keyword("LEFT", "RIGHT", "FULL"):
            kind = token.value.lower()
            self.accept_keyword("OUTER")
        else:
            self.accept_keyword("INNER")
        self.expect_keyword("JOIN")
        right = self._parse_table_primary()
        if kind == "cross":
            if self.at_keyword("ON", "USING"):
                self.error("CROSS JOIN cannot have an ON or USING clause")
            return JoinRef(left, right, kind, pos=start.pos)
        if self.accept_keyword("ON"):
            return JoinRef(left, right, kind, condition=self.parse_expr(), pos=start.pos)
        if self.accept_keyword("USING"):
            return JoinRef(left, right, kind, using=self._parse_name_list(), pos=start.pos)
        self.unexpected("ON or USING after JOIN")

    def _parse_table_primary(self) -> FromItem:
        token = self.current
        if self.at_op("("):
            if self.at_query_start(1) or self.peek().is_op("("):
                self.advance()
                query = self.parse_query()
                self.expect_op(")")
                alias = self._parse_alias()
                columns: tuple[str, ...] = ()
                if alias is not None and self.at_op("("):
                    columns = self._parse_name_list()
                return SubqueryRef(query, alias, columns, pos=token.pos)
            self.advance()
            item = self._parse_from_list()
            self.expect_op(")")
            return item
        name = self.expect_identifier("a table name")
        if self.at_op("."):
            self.error("schema-qualified table names are not supported")
        return TableRef(name, self._parse_alias(), pos=token.pos)

    # -- data manipulation ------------------------------------------------------

    def _parse_insert(self) -> Insert:
        start = self.expect_keyword("INSERT")
        self.expect_keyword("INTO")
        table = self.expect_identifier("a table name")
        columns: tuple[str, ...] = ()
        if self.at_op("(") and not self.at_query_start(1):
            columns = self._parse_name_list()
        if not (self.at_query_start() or self.at_op("(")):
            self.unexpected("VALUES or a query")
        source = self.parse_query()
        if not isinstance(source, Query):
            source = Query(source)
        return Insert(table, source, columns, pos=start.pos)

    def _parse_update(self) -> Update:
        start = self.expect_keyword("UPDATE")
        table = self.expect_identifier("a table name")
        alias = None
        if not self.at_keyword("SET"):
            alias = self._parse_alias()
        self.expect_keyword("SET")
        assignments = []
        seen: set[str] = set()
        while True:
            token = self.current
            column = self.expect_identifier("a column name")
            if self.accept_op("."):
                if column not in (table, alias):
                    self.error(f"SET column qualifier {column!r} does not name the updated table", token)
                column = self.expect_identifier("a column name")
            if column in seen:
                self.error(f"column {column!r} is assigned more than once", token)
            seen.add(column)
            self.expect_op("=")
            assignments.append((column, self.parse_expr()))
            if not self.accept_op(","):
                break
        where = self.parse_expr() if self.accept_keyword("WHERE") else None
        return Update(table, tuple(assignments), where, alias, pos=start.pos)

    def _parse_delete(self) -> Delete:
        start = self.expect_keyword("DELETE")
        self.expect_keyword("FROM")
        table = self.expect_identifier("a table name")
        alias = None if self.at_keyword("WHERE") else self._parse_alias()
        where = self.parse_expr() if self.accept_keyword("WHERE") else None
        return Delete(table, where, alias, pos=start.pos)

    # -- data definition ----------------------------------------------------------

    def _parse_create(self) -> CreateTable:
        start = self.expect_keyword("CREATE")
        self.expect_keyword("TABLE")
        if_not_exists = False
        if self.accept_word("IF"):
            self.expect_keyword("NOT")
            self.expect_keyword("EXISTS")
            if_not_exists = True
        name = self.expect_identifier("a table name")
        if self.accept_keyword("AS"):
            query = self.parse_query()
            return CreateTable(name, query=query, if_not_exists=if_not_exists, pos=start.pos)
        self.expect_op("(")
        columns = [self._parse_column_def()]
        while self.accept_op(","):
            columns.append(self._parse_column_def())
        self.expect_op(")")
        if len({c.name for c in columns}) != len(columns):
            self.error(f"duplicate column name in table {name!r}", start)
        return CreateTable(name, tuple(columns), if_not_exists=if_not_exists, pos=start.pos)

    def _parse_column_def(self) -> ColumnDef:
        token = self.current
        name = self.expect_identifier("a column name")
        type_name, dtype = self.parse_type_name()
        not_null = False
        default: Expr | None = None
        while True:
            if self.accept_keyword("NOT"):
                self.expect_keyword("NULL")
                not_null = True
            elif self.accept_keyword("NULL"):
                not_null = False
            elif self.accept_word("DEFAULT"):
                default = self._parse_concat()
            else:
                break
        return ColumnDef(name, dtype, type_name, not_null, default, pos=token.pos)

    def _parse_drop(self) -> DropTable:
        start = self.expect_keyword("DROP")
        self.expect_keyword("TABLE")
        if_exists = False
        if self.accept_word("IF"):
            self.expect_keyword("EXISTS")
            if_exists = True
        names = [self.expect_identifier("a table name")]
        while self.accept_op(","):
            names.append(self.expect_identifier("a table name"))
        return DropTable(tuple(names), if_exists, pos=start.pos)


def parse(sql: str) -> Statement:
    """Parse exactly one statement (a trailing semicolon is allowed)."""
    statements = Parser(sql).parse_script()
    if not statements:
        raise QueryError("empty SQL statement", source=sql, position=0)
    if len(statements) > 1:
        raise QueryError(
            f"expected a single statement, got {len(statements)}; use parse_script() for scripts",
            source=sql,
            position=statements[1].pos,
        )
    return statements[0]


def parse_script(sql: str) -> list[Statement]:
    """Parse a script of statements separated by semicolons."""
    return Parser(sql).parse_script()

