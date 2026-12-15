import csv
import json

import pytest

from pipewright.cli.main import main


@pytest.fixture
def project(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIPEWRIGHT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PIPEWRIGHT_NO_PLUGINS", "1")
    assert main(["init"]) == 0
    capsys.readouterr()
    return tmp_path


def _json(capsys):
    return json.loads(capsys.readouterr().out)


def test_init_creates_a_project_and_keeps_existing_files(project, capsys):
    for name in ("pipewright.toml", "pipelines/example.toml", "data/sample.csv"):
        assert (project / name).is_file()
    assert main(["init"]) == 0
    assert "exists" in capsys.readouterr().out


def test_run_executes_the_example_pipeline(project, capsys):
    assert main(["run", "example", "--no-progress", "-p", "min_amount=100"]) == 0
    assert "SUCCEEDED" in capsys.readouterr().out
    with open(project / "output" / "revenue_by_region.csv", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert {row["region"] for row in rows} == {"north", "east", "west"}
    assert sum(int(row["orders"]) for row in rows) == 4


def test_head_and_schema(project, capsys):
    assert main(["head", "data/sample.csv", "-n", "2", "-c", "order_id,region"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["order_id", "region"] and len(lines) == 4
    assert main(["--json", "schema", "data/sample.csv"]) == 0
    data = _json(capsys)
    assert data["rows"] == 12
    assert [(f["name"], f["type"]) for f in data["fields"]][:2] == [("order_id", "int"), ("region", "string")]


def test_query_over_a_file_with_parameters(project, capsys):
    sql = "SELECT region, count(*) AS n FROM orders WHERE amount > :min GROUP BY region ORDER BY region"
    assert main(["--json", "query", sql, "-t", "orders=data/sample.csv", "-p", "min=100"]) == 0
    assert _json(capsys) == [{"region": "east", "n": 1}, {"region": "north", "n": 2}, {"region": "west", "n": 1}]


def test_validate_reports_failures_with_exit_status(project, capsys):
    rules = project / "rules.toml"
    rules.write_text('[[rules]]\ntype = "unique"\ncolumn = "order_id"\n')
    assert main(["validate", "data/sample.csv", "--rules", str(rules)]) == 0
    assert "PASSED" in capsys.readouterr().out
    rules.write_text('[[rules]]\ntype = "range"\ncolumn = "amount"\nmin = 50\n')
    assert main(["--json", "validate", "data/sample.csv", "--rules", str(rules)]) == 1
    assert _json(capsys)["passed"] is False


def test_convert_between_formats(project, capsys):
    assert main(["convert", "data/sample.csv", "paid.jsonl", "-c", "order_id,status", "--limit", "3"]) == 0
    assert "wrote 3 rows" in capsys.readouterr().out
    records = [json.loads(line) for line in (project / "paid.jsonl").read_text().splitlines()]
    assert records[0] == {"order_id": 1001, "status": "paid"} and len(records) == 3


def test_components_lists_registered_names(project, capsys):
    assert main(["--json", "components", "sinks"]) == 0
    entries = {entry["name"]: entry for entry in _json(capsys)}
    assert entries["csv"]["kind"] == "sink" and "module" in entries["csv"]


@pytest.mark.parametrize(
    ("argv", "status", "message"),
    [
        (["head", "missing.csv"], 4, "no file named 'missing.csv'"),
        (["run", "nope"], 4, "no pipeline named 'nope'"),
        (["query", "SELECT * FROM", "-t", "orders=data/sample.csv"], 6, "^"),
        (["run", "example", "-p", "min_amount=lots"], 3, "min_amount"),
        (["frobnicate"], 2, "invalid choice"),
    ],
)
def test_errors_map_to_exit_codes(project, capsys, argv, status, message):
    assert main(argv) == status
    assert message in capsys.readouterr().err


def test_json_mode_reports_errors_as_json(project, capsys):
    assert main(["--json", "schema", "missing.csv"]) == 4
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "not_found" and error["exit_code"] == 4
