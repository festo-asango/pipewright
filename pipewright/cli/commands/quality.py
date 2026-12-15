"""Data quality commands: ``validate`` and ``profile``.

``validate`` checks a dataset against a rule suite (``--rules``, TOML or
JSON) or a data contract (``--contract``) and exits with status 1 when the
``--fail-on`` policy is violated, so it can gate CI jobs.  ``profile``
summarises every column and renders the profile as text, Markdown, HTML or
JSON, optionally into a file.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..args import add_input_options, input_from_args, non_negative_int, positive_int, split_list
from ..errors import ExitCode, UsageError
from ..registry import command

if TYPE_CHECKING:
    from ...core.table import Table
    from ...report import Report
    from ...validate import TableProfile, ValidationReport
    from ..app import CliApp

FAIL_ON = ("error", "warning", "info", "never")


@command("validate", help="check a dataset against rules or a data contract", order=40)
def validate_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("data", help="file, glob, directory or URL to read")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--rules", metavar="FILE", help="rule suite file (TOML or JSON)")
    source.add_argument("--contract", metavar="FILE", help="data contract file (TOML or JSON)")
    parser.add_argument("--fail-on", choices=FAIL_ON, default="error", help="lowest severity that fails the check (default: error)")
    parser.add_argument("--fail-fast", action="store_true", help="stop at the first failed error-level rule")
    parser.add_argument("--format", choices=("text", "markdown", "json"), default="text", help="report format")
    parser.add_argument("--only", metavar="RULE_IDS", help="run only these rules (comma-separated ids)")
    parser.add_argument("-v", "--verbose", action="store_true", help="list passed rules too")
    add_input_options(parser)
    return run_validate


def _suite(args: argparse.Namespace) -> Any:
    from ...validate import Contract, Suite

    if args.contract:
        return Contract.load(args.contract).suite()
    return Suite.from_file(args.rules)


def run_validate(args: argparse.Namespace, app: "CliApp") -> int:
    """Validate and print the report; status 1 when the policy is violated."""
    from ...validate import Suite, Validator

    suite = _suite(args)
    only = split_list(args.only)
    if only:
        missing = [rule_id for rule_id in only if rule_id not in suite]
        if missing:
            raise UsageError(f"unknown rule id(s): {', '.join(missing)}", details={"available": suite.ids})
        suite = Suite([suite.get(rule_id) for rule_id in only], name=suite.name)
    table = input_from_args(args, args.data)
    validator = Validator(suite, fail_on=args.fail_on, fail_fast=args.fail_fast, dataset=args.data)
    report = validator.run(table)
    passed = report.passes(args.fail_on)
    if app.output.json_mode or args.format == "json":
        app.output.json({**report.to_dict(), "policy": args.fail_on, "ok": passed})
    elif args.format == "markdown":
        app.output.print(_markdown(report, passed))
    else:
        app.output.print(report.to_text(verbose=args.verbose))
    return ExitCode.OK if passed else ExitCode.FAILURE


def _markdown(report: "ValidationReport", passed: bool) -> str:
    from ...report import render, validation_summary

    results = [
        {
            "rule": r.rule_id,
            "severity": r.severity.value,
            "passed": r.passed,
            "failing_rows": r.failing_count if r.row_level else None,
            "message": r.error or r.message,
        }
        for r in report.results
    ]
    title = f"Validation of {report.dataset}" if report.dataset else "Validation results"
    return render(validation_summary({"passed": passed, "results": results}, title=title), "markdown").rstrip("\n")


@command("profile", help="summarise the columns of a dataset", order=41)
def profile_command(parser: argparse.ArgumentParser) -> Any:
    parser.add_argument("data", help="file, glob, directory or URL to read")
    parser.add_argument("--format", choices=("text", "markdown", "html", "json"), help="output format (default: text, or from --output)")
    parser.add_argument("-o", "--output", metavar="FILE", help="write the profile to FILE instead of standard output")
    parser.add_argument("-c", "--columns", metavar="A,B", help="only profile these columns")
    parser.add_argument("--top-k", type=non_negative_int, default=5, metavar="N", help="most frequent values per column")
    parser.add_argument("--sample-rows", type=positive_int, metavar="N", help="profile an evenly spaced sample of N rows")
    add_input_options(parser)
    return run_profile


_SUFFIX_FORMATS = {".md": "markdown", ".markdown": "markdown", ".html": "html", ".htm": "html", ".json": "json"}


def run_profile(args: argparse.Namespace, app: "CliApp") -> int:
    from ...validate import ProfileOptions, profile_table

    fmt = args.format or ("json" if app.output.json_mode and not args.output else None)
    if fmt is None:
        fmt = _SUFFIX_FORMATS.get(Path(args.output).suffix.lower(), "text") if args.output else "text"
    table = input_from_args(args, args.data)
    columns = split_list(args.columns)
    options = ProfileOptions(top_k=args.top_k, sample_rows=args.sample_rows, columns=tuple(columns) if columns else None)
    profile = profile_table(table, options, name=Path(args.data).name)
    text = _render_profile(profile, fmt)
    if not args.output:
        app.output.print(text.rstrip("\n"))
        return ExitCode.OK
    target = Path(args.output).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    app.output.emit({"output": str(target), "format": fmt, "columns": len(profile)}, f"wrote {fmt} profile of {len(profile)} columns to {target}")
    return ExitCode.OK


def _render_profile(profile: "TableProfile", fmt: str) -> str:
    if fmt == "json":
        return profile.to_json()
    if fmt == "text":
        return profile.to_text()
    from ...report import render

    return render(_profile_report(profile), fmt)


def _profile_report(profile: "TableProfile") -> "Report":
    """A report with an overview table and one section per column."""
    from ...report import Report

    report = Report(f"Profile of {profile.name}" if profile.name else "Data profile")
    report.key_values([("Rows", profile.row_count), ("Profiled rows", profile.profiled_rows), ("Columns", len(profile))])
    report.table(_overview(profile), title="Columns", formats={"nulls %": "percent", "mean": "significant:4"})
    for column in profile:
        section = report.section(column.name)
        pairs: list[tuple[str, Any]] = [("Type", column.dtype), ("Distinct", column.distinct), ("Null ratio", f"{column.null_ratio:.1%}")]
        if column.min is not None:
            pairs += [("Min", column.min), ("Max", column.max)]
        if column.is_numeric:
            pairs += [("Mean", column.mean), ("Std dev", column.std)]
        section.key_values(pairs)
        if column.top_values:
            section.bullets([f"{value!r}: {count}" for value, count in column.top_values])
    return report


def _overview(profile: "TableProfile") -> "Table":
    from ...core.schema import Schema
    from ...core.table import Table

    rows = [
        {
            "column": c.name,
            "type": c.dtype,
            "nulls %": c.null_ratio,
            "distinct": c.distinct,
            "min": None if c.min is None else str(c.min),
            "max": None if c.max is None else str(c.max),
            "mean": c.mean if c.is_numeric else None,
        }
        for c in profile
    ]
    schema = Schema.of(column="string", type="string", **{"nulls %": "float"}, distinct="int", min="string", max="string", mean="float")
    return Table(schema, rows)
