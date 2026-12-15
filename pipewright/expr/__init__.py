"""Row-level expression language.

Expressions are small formulas evaluated against one row (a mapping of column
name to value) at a time, used by filters, derived columns, validation rules
and pipeline configs::

    >>> from pipewright.expr import compile_expr
    >>> expr = compile_expr("upper(name) || ' (' || cast(age as string) || ')'")
    >>> expr({"name": "ada", "age": 36})
    'ADA (36)'

The language has SQL semantics: ``null`` propagates through arithmetic and
comparisons, ``and``/``or``/``not`` use three-valued logic and division by
zero yields ``null``.  Beyond the operators it offers ``in``, ``between``,
``like``/``ilike``, regular expressions (``~``), ``is [not] null``,
``case`` expressions, casts, typed literals (``date '2024-01-31'``,
``interval '5 minutes'``), list/map access and a library of scalar functions
registered in :data:`pipewright.core.registry.FUNCTIONS`.

Main entry points:

* :func:`compile_expr` - parse, type check, optimize and compile once;
* :func:`evaluate` - one-off evaluation;
* :func:`parse` / :func:`to_source` - convert between text and trees;
* :func:`referenced_columns`, :func:`type_check`, :func:`validate` - analysis
  without evaluation.
"""

from __future__ import annotations

from ..core.errors import ExpressionError
from . import functions as functions
from .analysis import (
    bind_parameters,
    column_order,
    complexity,
    is_constant,
    parameters,
    partition_conjuncts,
    referenced_functions,
    rename_columns,
    split_conjuncts,
    substitute,
)
from .api import CompiledExpr, compile_expr, evaluate, parse, referenced_columns, type_check, validate
from .compiler import Compiler, compile_tree
from .diagnostics import render as format_error
from .evaluator import Evaluator, evaluate_tree
from .functions import ScalarFunction, describe_functions, list_functions, scalar
from .lexer import tokenize
from .nodes import (
    Between,
    BinaryOp,
    BoolOp,
    Call,
    Case,
    Cast,
    Column,
    Comparison,
    Index,
    InList,
    IsBool,
    IsDistinct,
    IsNull,
    Like,
    ListExpr,
    Literal,
    Member,
    Node,
    NodeTransformer,
    NodeVisitor,
    Not,
    Parameter,
    RegexMatch,
    Unary,
    When,
    col,
    conjunction,
    disjunction,
    lit,
    walk,
)
from .optimizer import Optimizer, is_deterministic, optimize
from .printer import dump, to_source
from .tokens import Token, TokenKind
from .typecheck import TypeChecker, TypeReport, infer_type

__all__ = [
    "Between",
    "BinaryOp",
    "BoolOp",
    "Call",
    "Case",
    "Cast",
    "Column",
    "Comparison",
    "CompiledExpr",
    "Compiler",
    "Evaluator",
    "ExpressionError",
    "InList",
    "Index",
    "IsBool",
    "IsDistinct",
    "IsNull",
    "Like",
    "ListExpr",
    "Literal",
    "Member",
    "Node",
    "NodeTransformer",
    "NodeVisitor",
    "Not",
    "Optimizer",
    "Parameter",
    "RegexMatch",
    "ScalarFunction",
    "Token",
    "TokenKind",
    "TypeChecker",
    "TypeReport",
    "Unary",
    "When",
    "bind_parameters",
    "col",
    "column_order",
    "compile_expr",
    "compile_tree",
    "complexity",
    "conjunction",
    "describe_functions",
    "disjunction",
    "dump",
    "evaluate",
    "evaluate_tree",
    "format_error",
    "functions",
    "infer_type",
    "is_constant",
    "is_deterministic",
    "list_functions",
    "lit",
    "optimize",
    "parameters",
    "parse",
    "partition_conjuncts",
    "referenced_columns",
    "referenced_functions",
    "rename_columns",
    "scalar",
    "split_conjuncts",
    "substitute",
    "to_source",
    "tokenize",
    "type_check",
    "validate",
    "walk",
]
