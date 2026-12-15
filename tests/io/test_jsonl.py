import pytest

from pipewright.core import ConnectorError, RunContext
from pipewright.io.jsonl import JsonLinesSource

MIXED = '{"id": 1}\nnot json\n[1, 2]\n\n{"id": 2, "tag": "x"}\n{"id": "three"}\n'


def test_bad_line_policies(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text(MIXED)
    with pytest.raises(ConnectorError, match="line 2: invalid JSON"):
        JsonLinesSource(path).read()
    ctx = RunContext()
    assert JsonLinesSource(path, on_error="skip").read(ctx).column("id") == [1, 2, "three"]
    assert ctx.metrics.counters["bad_lines"] == 2
    assert ctx.metrics.counters["rows_read"] == 3
    collecting = JsonLinesSource(path, on_error="collect")
    assert len(collecting.read()) == 3
    assert [e.line_number for e in collecting.errors] == [2, 3]
