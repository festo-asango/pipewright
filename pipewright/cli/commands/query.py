"""``pipewright query`` (SQL over files) and ``pipewright expr`` (row expressions).

``query`` registers every ``--table NAME=PATH`` as a table of an in-memory
:class:`pipewright.sql.Database` and runs one statement against them::

    pipewright query "SELECT region, sum(amount) AS total FROM sales GROUP BY region" \\
        --table sales=data/sales.csv --format markdown

``expr`` evaluates an expression against a row given as JSON, which helps
when writing filters and derived columns for pipeline files.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..args import non_negative_int, parse_assignments, parse_table_specs, read_input
from ..errors import ExitCode, UsageError
from ..output import TABLE_FORMATS, format_cell, jsonable
from ..registry import command

if TYPE_CHECKING:
    from ...core.table import Table
    from ..app import CliApp


@command("query", help="run SQL over data files", order=34)
def query_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("sql", help="the SQL statement; '-' reads it from standard input, '@FILE' from a file")
    parser.add_argument(
        "-t", "--table", dest="tables", action="append", default=[], metavar="NAME=PATH",
        help="make a file available as table NAME (default name: the file stem; repeatable)",
    )
    parser.add_argument("-p", "--param", dest="params", action="append", default=[], metavar="NAME=VALUE", help="value for :NAME in the query (repeatable)")
    parser.add_argument("--format", choices=TABLE_FORMATS, help="output format (default: text, or json with --json)")
    parser.add_argument("--max-rows", type=non_negative_int, metavar="N", help="print at most N rows")
    parser.add_argument("--explain", action="store_true", help="print the query plan instead of running it")
    parser.add_argument("--timing", action="store_true", help="report load and query time on standard error")
    return run_query


def _sql_text(args: argparse.Namespace) -> str:
    if args.sql == "-":
        return sys.stdin.read()
    if args.sql.startswith("@"):
        path = Path(args.sql[1:]).expanduser()
        if not path.is_file():
            raise UsageError(f"SQL file {str(path)!r} does not exist")
        return path.read_text(encoding="utf-8")
    return args.sql


def load_tables(specs: dict[str, str]) -> dict[str, "Table"]:
    """Read every ``NAME=PATH`` table specification."""
    return {name: read_input(path) for name, path in specs.items()}


def run_query(args: argparse.Namespace, app: "CliApp") -> int:
    from ...sql import Database

    sql = _sql_text(args)
    if not sql.strip():
        raise UsageError("the SQL statement is empty")
    started = time.perf_counter()
    database = Database(load_tables(parse_table_specs(args.tables)))
    loaded = time.perf_counter()
    params = parse_assignments(args.params, what="query parameter")
    if args.explain:
        plan = database.explain(sql, params)
        app.output.emit({"plan": plan.splitlines()}, plan)
        return ExitCode.OK
    result = database.query(sql, params)
    finished = time.perf_counter()
    if args.timing:
        app.output.note(f"loaded {len(database)} table(s) in {loaded - started:.3f}s, query took {finished - loaded:.3f}s")
    app.output.table(result, args.format, max_rows=args.max_rows)
    return ExitCode.OK


@command("expr", help="evaluate a row expression", order=35)
def expr_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("expression", help="the expression, e.g. \"upper(name) || '!'\"")
    parser.add_argument("--row", default="{}", metavar="JSON", help="column values as a JSON object (default: {})")
    parser.add_argument("--set", dest="values", action="append", default=[], metavar="COLUMN=VALUE", help="set one column (repeatable)")
    parser.add_argument("--check", action="store_true", help="only parse and type check; print referenced columns and the type")
    return run_expr


def _row(args: argparse.Namespace) -> dict[str, Any]:
    try:
        row = json.loads(args.row)
    except json.JSONDecodeError as exc:
        raise UsageError(f"--row is not valid JSON: {exc.msg} at column {exc.colno}") from exc
    if not isinstance(row, dict):
        raise UsageError(f"--row must be a JSON object, not {type(row).__name__}")
    row.update(parse_assignments(args.values, what="column value"))
    return row


def run_expr(args: argparse.Namespace, app: "CliApp") -> int:
    from ...core.schema import Schema
    from ...expr import compile_expr

    row = _row(args)
    schema = Schema.infer([row]) if row else None
    compiled = compile_expr(args.expression, schema)
    info = {"expression": compiled.source, "columns": sorted(compiled.columns), "type": compiled.output_type.value}
    if args.check:
        app.output.emit(info, lambda: f"type: {info['type']}\ncolumns: {', '.join(info['columns']) or '(none)'}")
        return ExitCode.OK
    missing = sorted(c for c in compiled.columns if c not in row)
    if missing:
        raise UsageError(
            f"the expression uses column(s) without a value: {', '.join(missing)}",
            details={"hint": "pass them with --row '{...}' or --set COLUMN=VALUE"},
        )
    value = compiled.evaluate(row)
    app.output.emit({**info, "value": jsonable(value)}, format_cell(value))
    return ExitCode.OK
