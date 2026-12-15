"""``pipewright init``: scaffold a new project.

The scaffold is a working example rather than empty placeholders::

    pipewright.toml            project settings (home directory, pipelines directory)
    pipelines/example.toml     read data/sample.csv, keep paid orders, total them per region
    data/sample.csv            a dozen sample orders
    .gitignore                 ignores the local home and pipeline output

``pipewright run example`` works right after ``init``.  Existing files are
kept unless ``--force`` is given.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.errors import ConfigError
from ..errors import ExitCode
from ..registry import command

if TYPE_CHECKING:
    from ..app import CliApp

_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")

PROJECT_TEMPLATE = """\
# pipewright project settings; see `pipewright --help`.
[project]
name = "{name}"

[settings]
# Catalog, run checkpoints, caches and schedules live here (relative to this file).
home = ".pipewright"
pipelines_dir = "pipelines"
log_level = "INFO"
max_workers = 4
"""

PIPELINE_TEMPLATE = """\
name = "example"
description = "Total paid orders per region"

[params]
min_amount = {{ type = "float", default = 0 }}

[[steps]]
id = "orders"
source = "csv"
path = "../data/sample.csv"

[[steps]]
id = "paid"
transform = "filter"
input = "orders"
where = "status = 'paid' and amount >= ${{param.min_amount}}"

[[steps]]
id = "by_region"
transform = "aggregate"
input = "paid"
by = ["region"]
aggregations = {{ orders = "count(*)", revenue = "sum(amount)" }}

[[steps]]
id = "report"
sink = "csv"
input = "by_region"
path = "../output/revenue_by_region.csv"
"""

SAMPLE_CSV = """\
order_id,region,status,amount,ordered_at
1001,north,paid,120.50,2024-05-01
1002,south,paid,75.00,2024-05-01
1003,north,cancelled,33.10,2024-05-02
1004,east,paid,210.00,2024-05-02
1005,south,open,48.90,2024-05-03
1006,west,paid,15.25,2024-05-03
1007,north,paid,99.99,2024-05-04
1008,east,open,61.00,2024-05-04
1009,west,paid,180.00,2024-05-05
1010,south,paid,42.42,2024-05-05
1011,east,cancelled,12.00,2024-05-06
1012,north,paid,300.00,2024-05-06
"""

GITIGNORE = """\
.pipewright/
output/
"""


def project_files(name: str) -> dict[str, str]:
    """Relative path -> content of every scaffold file."""
    return {
        "pipewright.toml": PROJECT_TEMPLATE.format(name=name),
        "pipelines/example.toml": PIPELINE_TEMPLATE.format(),
        "data/sample.csv": SAMPLE_CSV,
        ".gitignore": GITIGNORE,
    }
