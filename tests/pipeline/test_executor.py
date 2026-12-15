import pytest

from pipewright.core.context import RunContext
from pipewright.core.events import EventRecorder
from pipewright.pipeline.executor import ExecutionOptions, SequentialExecutor
from pipewright.pipeline.model import Pipeline
from pipewright.pipeline.planner import plan_pipeline
from pipewright.pipeline.results import RunStatus


def run(pipeline, params=None, *, ctx=None, **options):
    plan = plan_pipeline(pipeline, params)
    return SequentialExecutor().execute(plan, ctx or RunContext(), ExecutionOptions(**options))


def test_linear_pipeline_runs_and_publishes_events(toys):
    p = Pipeline("orders", params={"env": "dev"})
    p.source("raw", "toy_rows", count=5)
    p.transform("paid", "toy_filter", input="raw", where="status == 'paid'")
    p.sink("out", "toy_memory", input="paid", key="${param.env}")
    ctx = RunContext()
    recorder = EventRecorder(ctx.events)
    result = run(p, {"env": "prod"}, ctx=ctx)
    assert result.status is RunStatus.SUCCEEDED
    assert (result["paid"].rows_in, result["paid"].rows_out) == (5, 2)
    assert toys["prod"].column("id") == [1, 3]
    assert recorder.kinds()[0] == "run.started" and recorder.kinds()[-1] == "run.finished"
    assert recorder.kinds().count("step.finished") == 3
    finished = {e.payload["step"]: e.payload for e in recorder.events if e.kind == "step.finished"}
    assert (finished["paid"]["inputs"], finished["paid"]["outputs"]) == (["raw"], ["paid"])


@pytest.mark.parametrize("fail_fast, succeeded", [(True, ["a"]), (False, ["a", "x"])])
def test_failures_skip_downstream_steps(toys, fail_fast, succeeded):
    p = Pipeline("branches")
    p.source("a", "toy_rows")
    p.transform("b", "toy_flaky", input="a", failures=1)
    p.sink("c", "toy_memory", input="b")
    p.source("x", "toy_rows")
    result = run(p, fail_fast=fail_fast)
    assert result.status is RunStatus.FAILED
    assert result.failed == ["b"] and result["b"].error == "ValueError: failure 1"
    assert result.succeeded == succeeded
    assert result["c"].skipped
