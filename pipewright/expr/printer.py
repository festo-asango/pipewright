"""Render expression trees back to source text.

:func:`to_source` produces text that parses back to an equal tree
(``parse(to_source(tree)) == tree``) while inserting only the parentheses
that operator precedence requires.  :func:`dump` renders an indented
structural view that is handy when debugging the parser or optimizer.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import math
from typing import Any

from ..core.errors import ExpressionError
from .literals import literal_prefix, temporal_text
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
    NodeVisitor,
    Not,
    Parameter,
    RegexMatch,
    Unary,
    When,
)
from .tokens import KEYWORDS

ATOM = 120
POSTFIX = 110
UNARY = 100
_BINARY_PRECEDENCE = {"||": 70, "+": 80, "-": 80, "*": 90, "/": 90, "%": 90}
_PREDICATE = 60
_COMPARE = 50
_IS = 40
_NOT = 30
_BOOL_PRECEDENCE = {"and": 20, "or": 10}
_DUMP_ATTRIBUTES = ("op", "name", "negated", "case_insensitive", "safe")
_ESCAPES = {"\\": "\\\\", "'": "\\'", "\n": "\\n", "\t": "\\t", "\r": "\\r", "\0": "\\0"}
