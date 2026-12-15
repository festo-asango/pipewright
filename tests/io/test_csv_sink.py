import datetime

import pytest

from pipewright.core import Table
from pipewright.io.csv_sink import CsvSink
from pipewright.io.csv_source import CsvSource


@pytest.fixture
def table():
    return Table.from_rows(
        [
            {"id": 1, "name": "a,b", "day": datetime.date(2024, 1, 31), "price": 2.5, "ok": True},
            {"id": 2, "name": None, "day": None, "price": None, "ok": False},
        ]
    )


@pytest.mark.parametrize("name", ["out.csv", "out.csv.gz"])
def test_round_trip(tmp_path, table, name):
    target = tmp_path / name
    assert CsvSink(target).write(table).rows_written == 2
    assert CsvSource(target).read() == table
