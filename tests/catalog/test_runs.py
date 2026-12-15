import datetime as dt

import pytest

from pipewright.catalog.database import CatalogDatabase
from pipewright.catalog.models import RunStatus
from pipewright.catalog.runs import RunStore

UTC = dt.timezone.utc


def at(*args):
    return dt.datetime(*args, tzinfo=UTC)


@pytest.fixture
def runs():
    db = CatalogDatabase()
    yield RunStore(db, clock=lambda: at(2024, 6, 1, 12))
    db.close()


def test_run_lifecycle(runs):
    runs.start_run("daily_sales", run_id="run_1", params={"day": "2024-06-01"})
    finished = runs.finish_run("run_1", metrics={"rows": 42}, finished_at=at(2024, 6, 1, 12, 5))
    assert finished.status is RunStatus.SUCCESS
    assert finished.duration == 300
    assert finished.params == {"day": "2024-06-01"}


def test_queries_by_pipeline_and_status(runs):
    for index, (pipeline, day, status) in enumerate([("daily", 1, "success"), ("daily", 2, "failed"), ("hourly", 3, "success")]):
        runs.start_run(pipeline, run_id=f"r{index}", started_at=at(2024, 6, day, 1))
        runs.finish_run(f"r{index}", status, finished_at=at(2024, 6, day, 2))
    assert [r.run_id for r in runs.list_runs(pipeline="daily")] == ["r1", "r0"]
    assert [r.run_id for r in runs.list_runs(status="failed")] == ["r1"]
