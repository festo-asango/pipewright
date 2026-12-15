import datetime

from pipewright.core import DataType
from pipewright.io.csv_source import CsvSource


def _file(tmp_path, text, name="data.csv"):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_header_and_type_inference(tmp_path):
    path = _file(tmp_path, "id,price,when,flag,zip\n1,2.5,2024-01-31,yes,01234\n2,,2024-02-01,no,99999\n")
    table = CsvSource(path).read()
    assert table.schema.types == [DataType.INT, DataType.FLOAT, DataType.DATE, DataType.BOOL, DataType.STRING]
    assert table.rows[0] == {"id": 1, "price": 2.5, "when": datetime.date(2024, 1, 31), "flag": True, "zip": "01234"}
    assert table.rows[1]["price"] is None


def test_null_values_skip_rows_and_comments(tmp_path):
    text = "exported 2024-01-01\nid,name\n1,NA\n# comment\n\n2,-\n3,bob\n"
    table = CsvSource(_file(tmp_path, text), skip_rows=1, comment="#", null_values=["NA", "-"]).read()
    assert table.rows == [{"id": 1, "name": None}, {"id": 2, "name": None}, {"id": 3, "name": "bob"}]
