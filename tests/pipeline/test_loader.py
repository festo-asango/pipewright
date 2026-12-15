import textwrap

import pytest

from pipewright.core.errors import ConfigError
from pipewright.pipeline.loader import load_pipeline
from pipewright.pipeline.step import StepKind

ORDERS_TOML = """
name = "orders"

[params]
env = { type = "string", default = "dev", choices = ["dev", "prod"] }

[defaults.source]
count = 4

[[steps]]
id = "raw"
source = "toy_rows"

[[steps]]
id = "paid"
kind = "transform"
type = "toy_filter"
input = "raw"
where = "status == 'paid'"
when = "env == 'prod'"

[[steps]]
id = "out"
sink = "toy_memory"
input = "paid"
key = "${param.env}"
"""
