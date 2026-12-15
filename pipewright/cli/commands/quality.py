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
