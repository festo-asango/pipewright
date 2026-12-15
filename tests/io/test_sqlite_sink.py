import datetime
import decimal

from pipewright.core import Table
from pipewright.io.sqlite_sink import SqliteSink
from pipewright.io.sqlite_source import SqliteSource


def test_round_trip_preserves_logical_types(tmp_path):
    table = Table.from_rows(
        [
            {"id": 1, "day": datetime.date(2024, 1, 2), "amount": decimal.Decimal("1.10"), "ok": True, "tags": ["a"]},
            {"id": 2, "day": None, "amount": None, "ok": False, "tags": []},
        ]
    )
    db = tmp_path / "out.db"
    assert SqliteSink(db, table="items", key="id").write(table).rows_written == 2
    assert SqliteSource(db, table="items").read().rows == table.rows
