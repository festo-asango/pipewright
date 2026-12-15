import datetime as dt

import pytest

from pipewright.core import Table
from pipewright.core.errors import ConfigError
from pipewright.report.document import Report, TableBlock, slugify


@pytest.fixture
def orders():
    return Table.from_rows(
        [
            {"id": 1, "customer": "ada", "amount": 12.5, "day": dt.date(2026, 1, 1)},
            {"id": 2, "customer": "bob", "amount": 7.25, "day": dt.date(2026, 1, 2)},
            {"id": 3, "customer": "cy", "amount": None, "day": None},
        ]
    )


def test_builder_methods_and_walk(orders):
    report = Report("Daily", metadata={"env": "test"})
    report.paragraph("Hello")
    with report.section("Orders") as section:
        section.table(orders, max_rows=2)
        with section.section("Details") as details:
            details.code("SELECT 1", "sql")
    report.divider()
    kinds = [(depth, block.kind) for depth, block in report.walk()]
    assert kinds == [(0, "paragraph"), (0, "section"), (1, "table"), (1, "section"), (2, "code"), (0, "divider")]
    assert len(report.find(TableBlock)) == 1
    assert [b.language for b in report.find("code")] == ["sql"]
    with pytest.raises(ConfigError):
        report.add("not a block")


def test_outline_assigns_unique_anchors():
    report = Report("R")
    report.section("Results")
    report.section("Results")
    report.heading("Custom", 3, anchor="results-1")
    report.section("Ünïcode Title!")
    entries = report.outline()
    assert [(e.level, e.anchor) for e in entries] == [(2, "results"), (2, "results-2"), (3, "results-1"), (2, "unicode-title")]
    assert slugify("  ") == "section"
