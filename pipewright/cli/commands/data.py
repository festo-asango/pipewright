"""Commands that look at and move data files: ``head``, ``schema``, ``convert`` and ``diff``.

Every command reads through :func:`pipewright.io.open_source`, so any
registered format works; the format comes from the file extension or
content unless ``--from`` names it, and ``-I KEY=VALUE`` passes connector
options (``-I delimiter=';' -I encoding=latin-1``).
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, Any

from ..args import add_input_options, input_from_args, non_negative_int, parse_assignments, read_input, split_list
from ..errors import ExitCode, UsageError
from ..output import TABLE_FORMATS
from ..registry import command

if TYPE_CHECKING:
    from ...core.table import Table
    from ..app import CliApp


def _select_columns(table: "Table", columns: str | None) -> "Table":
    names = split_list(columns)
    return table.select(names) if names else table


@command("head", help="print the first rows of a dataset", order=30)
def head_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("data", help="file, glob, directory or URL to read")
    parser.add_argument("-n", "--rows", type=non_negative_int, default=10, metavar="N", help="number of rows (default: 10)")
    parser.add_argument("-c", "--columns", metavar="A,B", help="only these columns, in this order")
    parser.add_argument("--format", choices=TABLE_FORMATS, help="output format (default: text, or json with --json)")
    parser.add_argument("--types", action="store_true", help="show column types under the header")
    add_input_options(parser)
    return run_head


def run_head(args: argparse.Namespace, app: "CliApp") -> int:
    table = _select_columns(input_from_args(args, args.data, limit=args.rows), args.columns)
    if args.format == "text" or (args.format is None and not app.output.json_mode):
        app.output.table(table, "text", show_types=args.types, footer=False)
    else:
        app.output.table(table, args.format)
    return ExitCode.OK


@command("schema", help="infer and print the schema of a dataset", order=31)
def schema_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("data", help="file, glob, directory or URL to read")
    parser.add_argument("--sample", type=non_negative_int, metavar="N", help="infer from the first N rows only (default: all rows)")
    parser.add_argument("--nulls", action="store_true", help="also count nulls per column")
    add_input_options(parser)
    return run_schema


def run_schema(args: argparse.Namespace, app: "CliApp") -> int:
    table = input_from_args(args, args.data, limit=args.sample or None)
    nulls = table.count_nulls() if args.nulls else {}
    if app.output.json_mode:
        data: dict[str, Any] = {"source": args.data, "rows": table.num_rows, **table.schema.to_dict()}
        if args.nulls:
            data["nulls"] = nulls
        app.output.json(data)
        return ExitCode.OK
    from ...core.schema import Field, Schema
    from ...core.table import Table

    fields = [Field("column", "string"), Field("type", "string"), Field("nullable", "bool")]
    if args.nulls:
        fields.append(Field("nulls", "int"))
    rows = [
        {"column": f.name, "type": f.dtype.value, "nullable": f.nullable, "nulls": nulls.get(f.name)}
        for f in table.schema
    ]
    sampled = " (sample)" if args.sample else ""
    app.output.print(app.output.style(f"{args.data}: {table.num_columns} columns, {table.num_rows} rows{sampled}", bold=True))
    app.output.table(Table(Schema(fields), rows), "text", footer=False)
    return ExitCode.OK
