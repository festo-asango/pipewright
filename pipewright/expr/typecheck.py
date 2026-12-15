"""Static type inference and validation of expression trees.

:class:`TypeChecker` assigns a :class:`~pipewright.core.types.DataType` to
every node.  Column types come from an optional
:class:`~pipewright.core.schema.Schema`; without one, columns are ``any`` and
only problems visible from literals and function signatures are reported.

Problems are collected rather than raised immediately, so a single pass can
report several of them.  Definite errors (unknown columns or functions,
wrong argument counts, operators applied to incompatible types, invalid
constant regular expressions ...) go to :attr:`TypeReport.errors`; suspicious
but legal constructs (comparing a string column with a number, which is
always false) go to :attr:`TypeReport.warnings`.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from ..core.errors import ColumnNotFoundError, ExpressionError, PipewrightError
from ..core.registry import FUNCTIONS
from ..core.schema import Schema
from ..core.types import DataType, can_cast
from .diagnostics import did_you_mean, make_error
from .functions import resolve
from .functions.base import UNKNOWN, unify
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

_ANY = DataType.ANY
_NULL = DataType.NULL
_BOOL = DataType.BOOL
_NUMERIC = frozenset({DataType.INT, DataType.FLOAT, DataType.DECIMAL, DataType.BOOL})
_DATES = frozenset({DataType.DATE, DataType.DATETIME})
_TEMPORAL_MEMBERS: dict[DataType, frozenset[str]] = {
    DataType.DATETIME: frozenset({"year", "month", "day", "hour", "minute", "second", "microsecond"}),
    DataType.DATE: frozenset({"year", "month", "day"}),
    DataType.TIME: frozenset({"hour", "minute", "second", "microsecond"}),
    DataType.DURATION: frozenset({"days", "seconds", "microseconds", "total_seconds"}),
}


@dataclasses.dataclass
class TypeReport:
    """Outcome of type checking one expression."""

    output_type: DataType
    types: dict[int, DataType]
    errors: list[PipewrightError]
    warnings: list[ExpressionError]

    @property
    def ok(self) -> bool:
        return not self.errors

    def type_of(self, node: Node) -> DataType:
        """Inferred type of ``node`` (which must belong to the checked tree)."""
        return self.types.get(id(node), _ANY)

    def raise_first(self) -> None:
        """Raise the first error, if any."""
        if self.errors:
            raise self.errors[0]
