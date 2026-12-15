import io

from pipewright.cli.errors import ExitCode, caret_pointer, error_payload, exit_code_for, format_error
from pipewright.cli.output import Output, render_delimited, render_text_table
from pipewright.core.errors import ConfigError, ExpressionError, NotFoundError, QueryError, ValidationFailed
from pipewright.core.schema import Schema
from pipewright.core.table import Table


def _table():
    schema = Schema.of(name="string", amount="float")
    return Table(schema, [{"name": "north", "amount": 120.5}, {"name": "south", "amount": None}])


def test_text_table_aligns_numbers_and_reports_hidden_rows():
    text = render_text_table(_table(), max_rows=1)
    lines = text.splitlines()
    assert lines[0].split() == ["name", "amount"]
    assert set(lines[1].replace(" ", "")) == {"-"}
    assert lines[2] == "north   120.5"
    assert lines[-1] == "(2 rows, showing first 1)"


def test_delimited_output_leaves_nulls_empty():
    assert render_delimited(_table()).splitlines() == ["name,amount", "north,120.5", "south,"]


def test_output_json_mode_suppresses_notes():
    out, err = io.StringIO(), io.StringIO()
    output = Output(out, err, json_mode=True, color=False)
    output.note("working")
    output.emit({"rows": 2}, "2 rows")
    assert err.getvalue() == ""
    assert out.getvalue().strip() == '{\n  "rows": 2\n}'


def test_exit_codes_follow_the_error_hierarchy():
    assert exit_code_for(NotFoundError("file", "x.csv")) == ExitCode.NOT_FOUND
    assert exit_code_for(QueryError("bad sql")) == ExitCode.EXPRESSION
    assert exit_code_for(ValidationFailed("rules failed")) == ExitCode.FAILURE
    assert exit_code_for(ConfigError("bad")) == ExitCode.CONFIG
    assert exit_code_for(RuntimeError("boom")) == ExitCode.INTERNAL


def test_expression_errors_point_at_the_offending_column():
    exc = ExpressionError("unexpected token", source="a + * b", position=4)
    assert caret_pointer(exc) == "a + * b\n    ^"
    assert format_error(exc).splitlines()[0] == "error: unexpected token"
    assert error_payload(exc)["error"]["exit_code"] == ExitCode.EXPRESSION
