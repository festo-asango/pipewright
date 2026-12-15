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


@command("convert", help="convert a dataset between formats", order=32)
def convert_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("input", help="file, glob, directory or URL to read")
    parser.add_argument("output", help="file (or directory for partitioned output) to write")
    add_input_options(parser)
    parser.add_argument("--to", dest="output_format", metavar="FORMAT", help="output format (default: from the output extension)")
    parser.add_argument(
        "-O", "--output-option", dest="output_options", action="append", default=[], metavar="KEY=VALUE",
        help="option for the output connector, e.g. compression=gzip (repeatable)",
    )
    parser.add_argument("--mode", choices=("overwrite", "append", "error", "ignore"), help="what to do if the output exists")
    parser.add_argument("-c", "--columns", metavar="A,B", help="only write these columns, in this order")
    parser.add_argument("--limit", type=non_negative_int, metavar="N", help="only convert the first N rows")
    return run_convert


def run_convert(args: argparse.Namespace, app: "CliApp") -> int:
    from ...io import open_sink

    table = _select_columns(input_from_args(args, args.input, limit=args.limit), args.columns)
    options = parse_assignments(args.output_options, what="output option")
    if args.mode:
        if "mode" in options:
            raise UsageError("give the write mode either with --mode or as -O mode=..., not both")
        options["mode"] = args.mode
    result = open_sink(args.output, args.output_format, **options).write(table)
    target = result.target or args.output
    data = {"input": args.input, "output": str(target), "rows": result.rows_written, "bytes": result.bytes_written}
    size = f" ({result.bytes_written} bytes)" if result.bytes_written else ""
    app.output.emit(data, f"wrote {result.rows_written} rows to {target}{size}")
    return ExitCode.OK


@command("diff", help="compare two versions of a dataset row by row", order=33)
def diff_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("old", help="the earlier version")
    parser.add_argument("new", help="the later version")
    parser.add_argument("-k", "--key", required=True, metavar="A,B", help="key columns identifying a row")
    parser.add_argument("-c", "--columns", metavar="A,B", help="only compare these columns")
    parser.add_argument("--tolerance", type=float, default=0.0, help="numeric differences up to this are ignored")
    parser.add_argument("--format", choices=("text", "markdown", "html", "json"), default="text", help="report format")
    parser.add_argument("--max-rows", type=non_negative_int, default=20, metavar="N", help="sample rows shown per section")
    parser.add_argument("--exit-code", action="store_true", help="exit with status 1 when the datasets differ")
    add_input_options(parser)
    return run_diff


def run_diff(args: argparse.Namespace, app: "CliApp") -> int:
    from ...report import render, table_diff

    options = parse_assignments(args.input_options, what="input option")
    old = read_input(args.old, args.input_format, options)
    new = read_input(args.new, args.input_format, options)
    columns = split_list(args.columns) or None
    diff = table_diff(old, new, split_list(args.key), columns=columns, tolerance=args.tolerance)
    if app.output.json_mode or args.format == "json":
        data = {
            "key": diff.key,
            "summary": diff.summary(),
            "columns_added": diff.columns_added,
            "columns_removed": diff.columns_removed,
            "columns_retyped": [{"column": n, "old": o.value, "new": t.value} for n, o, t in diff.columns_retyped],
            "changes": diff.changes_table().rows[: args.max_rows],
        }
        app.output.json(data)
    else:
        report = diff.to_report(f"{args.old} -> {args.new}", max_rows=args.max_rows)
        app.output.print(render(report, args.format).rstrip("\n"))
    return ExitCode.FAILURE if args.exit_code and diff.has_changes else ExitCode.OK
