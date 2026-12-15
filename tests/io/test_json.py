import json

import pytest

from pipewright.core import ConnectorError, Table
from pipewright.io.json_format import JsonSink, JsonSource


def test_source_reads_records_path(tmp_path):
    path = tmp_path / "api.json"
    path.write_text(json.dumps({"meta": {}, "data": {"items": [{"id": 1, "name": "ann"}, {"id": 2}]}}))
    table = JsonSource(path, records_path="data.items").read()
    assert table.rows == [{"id": 1, "name": "ann"}, {"id": 2, "name": None}]
    with pytest.raises(ConnectorError, match="'rows' is missing under data"):
        JsonSource(path, records_path="data.rows").read()


def test_sink_writes_compact_array(tmp_path):
    table = Table.from_rows([{"id": 1, "name": "ann"}, {"id": 2, "name": None}])
    target = tmp_path / "out.json"
    JsonSink(target, pretty=False).write(table)
    assert target.read_text() == '[{"id":1,"name":"ann"},{"id":2,"name":null}]\n'
    assert JsonSource(target).read() == table
