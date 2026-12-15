import pytest

from pipewright.core import Table
from pipewright.report.document import Report
from pipewright.report.render_text import TextRenderer, table_to_text


@pytest.fixture
def table():
    return Table.from_rows(
        [
            {"id": 1, "name": "Alice", "score": 91.5, "active": True},
            {"id": 2, "name": "Bob", "score": 78.25, "active": False},
            {"id": 3, "name": "Carol", "score": None, "active": None},
        ]
    )


def test_unicode_table_layout(table):
    text = table_to_text(table, width=60)
    lines = text.splitlines()
    assert lines[0] == "┌────┬───────┬───────┬────────┐"
    assert lines[1] == "│ id │ name  │ score │ active │"
    assert lines[3] == "│  1 │ Alice │ 91.50 │  true  │"
    assert lines[5] == "│  3 │ Carol │       │        │"
    assert lines[-1] == "└────┴───────┴───────┴────────┘"


def test_full_report_rendering(table):
    report = Report("Nightly", metadata={"env": "prod"})
    report.paragraph("Loaded **3** tables.")
    with report.section("Scores") as section:
        section.table(table, title="Players")
    text = TextRenderer(width=40).render(report)
    lines = text.splitlines()
    assert lines[:2] == ["Nightly", "======="]
    assert "env  prod" in lines
    assert "Loaded 3 tables." in lines
    assert lines[lines.index("Scores") + 1] == "------"
    assert "Players" in lines
    assert text.endswith("\n")
