from typing import Any

import pytest

from pipewright.core import RunContext, Table, TransformError
from pipewright.core.errors import Cancelled
from pipewright.transforms.base import TableTransform


class Halve(TableTransform):
    name = "halve"

    def __init__(self, keep_first: bool = True) -> None:
        self.keep_first = keep_first

    def process(self, table: Table, ctx: Any = None) -> Table:
        half = table.num_rows // 2
        return table.head(half) if self.keep_first else table.slice(half)


def numbers(n: int = 6) -> Table:
    return Table.from_rows([{"n": i} for i in range(n)])


def test_apply_records_row_counts_in_context_metrics():
    ctx = RunContext()
    result = Halve().apply(numbers(), ctx)
    assert result.column("n") == [0, 1, 2]
    counters = ctx.metrics.counters
    assert counters["transform.halve.rows_in"] == 6
    assert counters["transform.halve.rows_out"] == 3
    assert counters["transform.halve.calls"] == 1
    assert len(ctx.metrics.timers["transform.halve.seconds"]) == 1


def test_apply_works_without_context_and_rejects_non_tables():
    assert Halve(keep_first=False)(numbers()).column("n") == [3, 4, 5]
    with pytest.raises(TransformError, match="expects a Table"):
        Halve().apply([{"n": 1}])


def test_apply_honours_cancellation():
    ctx = RunContext()
    ctx.cancel_token.cancel("stop")
    with pytest.raises(Cancelled):
        Halve().apply(numbers(), ctx)
