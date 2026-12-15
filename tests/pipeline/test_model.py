import pytest

from pipewright.core.errors import ConfigError, PipelineError
from pipewright.pipeline.model import Pipeline
from pipewright.pipeline.step import Step


def make_pipeline():
    return Pipeline(
        "orders",
        params={"env": {"type": "string", "default": "dev"}},
        steps=[
            Step("raw", "source", "csv", options={"path": "orders.csv"}),
            Step("paid", "transform", "filter", inputs="raw", options={"where": "paid"}),
            Step("out", "sink", "jsonl", inputs="paid"),
        ],
    )


def test_lookup_suggests_close_ids():
    p = make_pipeline()
    assert p.step_ids == ["raw", "paid", "out"]
    assert p["paid"].type == "filter"
    with pytest.raises(PipelineError, match="has no step 'piad'; did you mean 'paid'"):
        p.get("piad")
    with pytest.raises(ConfigError, match="already has a step 'raw'"):
        p.add_step(Step("raw", "source", "csv"))


def test_remove_requires_cascade_and_rename_updates_inputs():
    p = make_pipeline()
    with pytest.raises(PipelineError, match="'paid', 'out' depend on it"):
        p.remove_step("raw")
    p.rename_step("raw", "orders")
    assert p["paid"].input_ids == ["orders"]
    assert p.remove_step("paid", cascade=True) == ["paid", "out"]


def test_defaults_layering():
    p = make_pipeline()
    p.set_defaults("source", encoding="utf-8", path="default.csv")
    assert p.effective_options("raw") == {"encoding": "utf-8", "path": "orders.csv"}
    with pytest.raises(ConfigError, match="did you mean 'sink'"):
        p.set_defaults("snk", x=1)

