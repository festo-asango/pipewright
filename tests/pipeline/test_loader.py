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


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def test_load_toml_with_shorthand_and_inline_options(tmp_path, toys):
    p = load_pipeline(write(tmp_path, "orders.toml", ORDERS_TOML), validate=False)
    assert p.step_ids == ["raw", "paid", "out"]
    assert p["raw"].kind is StepKind.SOURCE and p["raw"].type == "toy_rows"
    assert p["paid"].options == {"where": "status == 'paid'"} and p["paid"].condition == "env == 'prod'"
    assert p["out"].options == {"key": "${param.env}"}
    assert p.effective_options("raw") == {"count": 4}


def test_errors_name_the_step_and_option(tmp_path, toys):
    path = write(tmp_path, "bad.toml", ORDERS_TOML.replace('input = "raw"', 'input = "rwa"'))
    message = "step 'paid', option 'inputs': input 'rwa' is not a step of this pipeline; did you mean 'raw'"
    with pytest.raises(ConfigError, match=message):
        load_pipeline(path, check_components=False)


def test_extends_merges_inherited_steps(tmp_path, toys):
    write(tmp_path, "base.toml", ORDERS_TOML)
    child = write(
        tmp_path,
        "child.toml",
        """
        name = "child"
        extends = "base.toml"
        [[steps]]
        id = "raw"
        count = 10
        """,
    )
    p = load_pipeline(child, validate=False)
    assert p.name == "child" and p.step_ids == ["raw", "paid", "out"]
    assert p["raw"].options == {"count": 10}
