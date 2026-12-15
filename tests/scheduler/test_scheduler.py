import datetime as dt

import pytest

from pipewright.core.events import EventBus, EventRecorder
from pipewright.scheduler.clock import FakeClock
from pipewright.scheduler.jobs import RunStatus
from pipewright.scheduler.runner import TARGETS, InlineRunner
from pipewright.scheduler.scheduler import Scheduler

UTC = dt.timezone.utc


def at(*args):
    return dt.datetime(*args, tzinfo=UTC)


@pytest.fixture
def env():
    with TARGETS.snapshot():
        calls = []

        @TARGETS.register("record")
        def record(ctx):
            calls.append(ctx.state["scheduled_for"])

        @TARGETS.register("explode")
        def explode():
            raise RuntimeError("kaput")

        bus = EventBus()
        scheduler = Scheduler(runner=InlineRunner(), clock=FakeClock(at(2024, 1, 1)), events=bus)
        yield scheduler, EventRecorder(bus, "job.*"), calls


def test_jobs_fire_on_schedule(env):
    scheduler, recorder, calls = env
    scheduler.schedule("record", "*/15 * * * *", id="quarter")
    scheduler.run(until=at(2024, 1, 1, 1))
    assert calls == [at(2024, 1, 1, 0, 15), at(2024, 1, 1, 0, 30), at(2024, 1, 1, 0, 45), at(2024, 1, 1, 1)]
    assert recorder.kinds().count("job.finished") == 4
    assert scheduler.state("quarter").run_count == 4


def test_failures_publish_job_failed(env):
    scheduler, recorder, _ = env
    scheduler.schedule("explode", "0 * * * *", id="bad")
    scheduler.run(until=at(2024, 1, 1, 1))
    failed = [e.payload for e in recorder.events if e.kind == "job.failed"]
    assert failed[0]["error"] == "RuntimeError: kaput"
    assert scheduler.state("bad").last_status is RunStatus.FAILED
