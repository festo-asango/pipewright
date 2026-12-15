from pipewright.pipeline.builder import StepFunction
from pipewright.pipeline.model import Pipeline
from pipewright.pipeline.step import StepKind


def test_fluent_methods_separate_settings_from_options():
    p = Pipeline("orders")
    p.source("raw", "csv", path="orders.csv", retry=2, tags=["ingest"])
    p.transform("paid", "filter", input="raw", where="status == 'paid'", when="env == 'prod'")
    p.sink("out", "jsonl", input="paid", path="out.jsonl")
    assert p.step_ids == ["raw", "paid", "out"]
    assert p["raw"].options == {"path": "orders.csv"} and p["raw"].retry.max_attempts == 2
    assert p["paid"].condition == "env == 'prod'" and p["paid"].input_ids == ["raw"]


def test_handles_configure_and_chain_steps():
    p = Pipeline("p")
    (
        p.source("raw", "csv", path="a.csv")
        .timeout(30)
        .cached()
        .transform("paid", "filter", where="paid")
        .sink("out", "jsonl", path="out.jsonl")
    )
    assert p["raw"].timeout == 30 and p["raw"].cache is True
    assert [s.input_ids for s in p] == [[], ["raw"], ["paid"]]


def test_step_decorator_adds_function_steps():
    p = Pipeline("p")
    p.source("raw", "csv", path="a.csv")

    @p.step(input="raw", factor=3)
    def scale(raw, factor):
        return raw

    assert isinstance(scale, StepFunction)
    assert p["scale"].kind is StepKind.CUSTOM and p["scale"].options == {"factor": 3}
