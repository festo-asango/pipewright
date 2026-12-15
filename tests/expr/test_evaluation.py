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
