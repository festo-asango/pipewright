import pytest

from pipewright.core import ConnectorError
from pipewright.io.detect import detect_format


@pytest.mark.parametrize(
    ("name", "fmt"),
    [("a.CSV.gz", "csv"), ("a.tsv.bz2", "tsv"), ("events.ndjson", "jsonl"), ("doc.json.zip", "json"), ("shop.sqlite3", "sqlite")],
)
def test_format_from_extension(name, fmt):
    assert detect_format(name, for_writing=True) == fmt


def test_unknown_format_is_rejected(tmp_path):
    with pytest.raises(ConnectorError, match="cannot determine the format"):
        detect_format(tmp_path / "missing.unknown")
