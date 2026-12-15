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
