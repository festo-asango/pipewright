"""Generate docs/reference.md from the component registries.

Run from the repository root::

    python scripts/gen_reference.py            # rewrite docs/reference.md
    python scripts/gen_reference.py --check    # exit 1 if the file is stale

The reference lists every built-in source, sink, transform, expression
function, aggregate, validation rule and report renderer together with its
aliases, constructor options and the first line of its docstring, so the
documentation cannot drift from the code.
"""

from __future__ import annotations

import argparse
import inspect
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "docs" / "reference.md"

SECTIONS = [
    ("source", "Sources", "Read tables. Use as `source = \"<name>\"` in a pipeline step."),
    ("sink", "Sinks", "Write tables. Use as `sink = \"<name>\"` in a pipeline step."),
    ("transform", "Transforms", "Use as `kind = \"transform\"`, `type = \"<name>\"`."),
    ("function", "Expression functions", "Callable from expressions (`upper(name)`) and SQL."),
    ("aggregate", "Aggregates", "Usable in `aggregate` transforms (`sum(amount)`) and SQL `GROUP BY`."),
    ("rule", "Validation rules", "Use in rule lists as `{ type = \"<name>\", ... }`."),
    ("renderer", "Report renderers", "Output formats for reports."),
]
