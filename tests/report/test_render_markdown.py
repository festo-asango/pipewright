from pipewright.core import Table
from pipewright.report.document import Report
from pipewright.report.render_markdown import MarkdownRenderer, escape_cell, escape_markdown


def test_escaping():
    assert escape_markdown("a*b_c") == "a\\*b\\_c"
    assert escape_markdown("# not a heading") == "\\# not a heading"
    assert escape_markdown("- not a list\n1. nor this") == "\\- not a list\n1\\. nor this"
    assert escape_cell("a|b\nc") == "a\\|b<br>c"


def test_table_alignment_and_pipe_escaping():
    table = Table.from_rows([{"name": "a|b", "qty": 1, "ok": True}, {"name": "c", "qty": 20, "ok": False}])
    report = Report("T")
    report.table(table)
    text = MarkdownRenderer().render(report)
    assert text == "# T\n\n| name | qty | ok |\n| :--- | ---: | :---: |\n| a\\|b | 1 | true |\n| c | 20 | false |\n"


def test_headings_follow_section_depth():
    report = Report("Main")
    with report.section("First") as first:
        first.section("Inner").paragraph("x*y")
    assert MarkdownRenderer().render(report) == "# Main\n\n## First\n\n### Inner\n\nx\\*y\n"
