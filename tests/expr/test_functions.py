import pytest

from pipewright.core.registry import FUNCTIONS
from pipewright.core.types import DataType
from pipewright.expr.evaluator import evaluate_tree
from pipewright.expr.functions import ScalarFunction, scalar
from pipewright.expr.parser import parse


def ev(source, row=None):
    return evaluate_tree(parse(source), row or {})


@pytest.mark.parametrize(
    "source, expected",
    [
        ("upper('abc')", "ABC"),
        ("substr('hello', 2, 3)", "ell"),
        ("length('héllo')", 5),
        ("upper(null)", None),
    ],
)
def test_string_functions(source, expected):
    assert ev(source) == expected


@pytest.mark.parametrize(
    "source, expected",
    [
        ("coalesce(null, null, 3, 4)", 3),
        ("if(null, 'yes', 'no')", "no"),
        ("nullif(5, 5)", None),
    ],
)
def test_conditional_functions(source, expected):
    assert ev(source) == expected


def test_builtins_are_registered_with_metadata():
    upper = FUNCTIONS.get("upper")
    assert isinstance(upper, ScalarFunction)
    assert upper("abc") == "ABC"
    assert (upper.min_args, upper.max_args) == (1, 1)


def test_custom_function_registration():
    with FUNCTIONS.snapshot():

        @scalar("double_it", "x:number", returns=DataType.INT, category="test")
        def double_it(x):
            return x * 2

        assert ev("double_it(21)") == 42
    assert "double_it" not in FUNCTIONS
