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


def numeric_result(op: str, left: DataType, right: DataType) -> DataType:
    """Result type of an arithmetic operator applied to two numeric types."""
    if op == "/":
        if DataType.FLOAT in (left, right):
            return DataType.FLOAT
        return DataType.DECIMAL if DataType.DECIMAL in (left, right) else DataType.FLOAT
    if DataType.FLOAT in (left, right):
        return DataType.FLOAT
    if DataType.DECIMAL in (left, right):
        return DataType.DECIMAL
    return DataType.INT


def arithmetic_result(op: str, left: DataType, right: DataType) -> DataType | None:
    """Result type of ``left op right``, ``None`` when the combination is invalid."""
    if _NULL in (left, right):
        return _NULL
    if op == "||":
        if left is DataType.LIST and right is DataType.LIST:
            return DataType.LIST
        if DataType.LIST in (left, right) and _ANY in (left, right):
            return _ANY
        return DataType.STRING
    if _ANY in (left, right):
        return _ANY
    if left in _NUMERIC and right in _NUMERIC:
        return numeric_result(op, left, right)
    duration = DataType.DURATION
    if op in ("+", "-"):
        if left in _DATES and right is duration:
            return left
        if op == "+" and left is duration and right in _DATES:
            return right
        if op == "-" and left in _DATES and right in _DATES:
            return duration
        if left is duration and right is duration:
            return duration
        if op == "+" and left is right and left in (DataType.STRING, DataType.LIST, DataType.BYTES):
            return left
    if op == "*":
        if duration in (left, right) and (left in _NUMERIC or right in _NUMERIC):
            return duration
        if (left in (DataType.STRING, DataType.LIST) and right in (DataType.INT, DataType.BOOL)) or (
            right in (DataType.STRING, DataType.LIST) and left in (DataType.INT, DataType.BOOL)
        ):
            return left if left in (DataType.STRING, DataType.LIST) else right
    if op == "/" and left is duration:
        if right is duration:
            return DataType.FLOAT
        if right in _NUMERIC:
            return duration
    if op == "%" and left is duration and right is duration:
        return duration
    return None
