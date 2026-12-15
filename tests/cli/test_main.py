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
