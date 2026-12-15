import pytest

from pipewright.core.errors import ExpressionError
from pipewright.expr.compiler import compile_tree
from pipewright.expr.evaluator import Evaluator, evaluate_tree
from pipewright.expr.parser import parse

ROWS = [
    {"x": 1, "y": 2, "s": "bob"},
    {"x": None, "y": None, "s": None},
    {"x": 3, "y": 0, "s": "Ab"},
]

CORPUS = [
    "1 + 2 * 3 - 4 / 2",
    "x / y",
    "x > 1 and y < 3 or s = 'bob'",
    "case when x > 1 then 'big' when x = 1 then 'one' else 'small' end",
]


def outcome(fn, row):
    try:
        return ("value", fn(row))
    except ExpressionError as exc:
        return ("error", exc.message, exc.position)


@pytest.mark.parametrize("source", CORPUS)
def test_compiler_matches_evaluator(source):
    tree = parse(source)
    evaluator = Evaluator(source)
    compiled = compile_tree(tree, source=source)
    for row in ROWS:
        assert outcome(compiled, row) == outcome(lambda r: evaluator.evaluate(tree, r), row)


@pytest.mark.parametrize("source, row", [("x + 'a'", {"x": 1})])
def test_compiler_matches_evaluator_errors(source, row):
    tree = parse(source)
    expected = outcome(lambda r: Evaluator(source).evaluate(tree, r), row)
    assert expected[0] == "error"
    assert outcome(compile_tree(tree, source=source), row) == expected


def ev(source, row=None):
    return evaluate_tree(parse(source), row or {}, source=source)


class TestNullSemantics:
    @pytest.mark.parametrize("op", ["+", "/", "="])
    def test_binary_operators_propagate_null(self, op):
        assert ev(f"x {op} 1", {"x": None}) is None
        assert ev(f"1 {op} x", {"x": None}) is None

    @pytest.mark.parametrize("source", ["1 / 0", "7 % 0"])
    def test_division_by_zero_is_null(self, source):
        assert ev(source) is None

    @pytest.mark.parametrize(
        "a, b, conj, disj",
        [
            (True, None, None, True),
            (False, None, False, None),
            (None, None, None, None),
            (True, False, False, True),
        ],
    )
    def test_three_valued_logic(self, a, b, conj, disj):
        for left, right in ((a, b), (b, a)):
            assert ev("a and b", {"a": left, "b": right}) is conj
            assert ev("a or b", {"a": left, "b": right}) is disj

    def test_not_null_is_null(self):
        assert ev("not (x > 1)", {"x": None}) is None

    def test_in_list_with_nulls(self):
        assert ev("1 in (1, null)") is True
        assert ev("2 in (1, null)") is None

    def test_short_circuit_skips_unknown_columns(self):
        assert ev("false and missing") is False


def test_unknown_column_error():
    with pytest.raises(ExpressionError) as info:
        ev("amount * 2", {"amuont": 1})
    assert info.value.message == "unknown column 'amount'"
    assert info.value.details["hint"] == "did you mean 'amuont'?"
