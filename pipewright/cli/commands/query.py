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
