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


def comparable(op: str, left: DataType, right: DataType) -> bool:
    """Whether values of the two types can be compared with ``op`` at runtime."""
    if _ANY in (left, right) or _NULL in (left, right):
        return True
    if op in ("=", "!="):
        return True
    if left in _NUMERIC and right in _NUMERIC:
        return True
    if left in _DATES and right in _DATES:
        return True
    temporal = _DATES | {DataType.TIME, DataType.DURATION}
    if (left in temporal and right is DataType.STRING) or (right in temporal and left is DataType.STRING):
        return True
    return left is right and left is not DataType.MAP


def _equality_suspicious(left: DataType, right: DataType) -> bool:
    """True when ``=`` between the two types can never be true (e.g. string vs int)."""
    if _ANY in (left, right) or _NULL in (left, right) or left is right:
        return False
    if left in _NUMERIC and right in _NUMERIC or left in _DATES and right in _DATES:
        return False
    temporal = _DATES | {DataType.TIME, DataType.DURATION}
    return not ((left in temporal and right is DataType.STRING) or (right in temporal and left is DataType.STRING))


class TypeChecker(NodeVisitor[DataType]):
    """Infers node types and collects errors and warnings.

    ``schema`` supplies column types; with ``require_columns`` (the default)
    columns missing from it are errors.  ``source`` is used to point error
    messages at the offending text.
    """

    def __init__(self, schema: Schema | None = None, *, source: str | None = None, require_columns: bool = True) -> None:
        self.schema = schema
        self.source = source
        self.require_columns = require_columns
        self.types: dict[int, DataType] = {}
        self.errors: list[PipewrightError] = []
        self.warnings: list[ExpressionError] = []

    def check(self, node: Node) -> TypeReport:
        output = self.infer(node)
        return TypeReport(output, self.types, self.errors, self.warnings)

    def infer(self, node: Node) -> DataType:
        dtype = self.visit(node)
        self.types[id(node)] = dtype
        return dtype

    def error(self, node: Node, message: str, *, hint: str | None = None) -> None:
        position = node.pos if node.pos >= 0 else None
        end = node.end if node.end >= 0 else None
        self.errors.append(make_error(message, self.source, position, end=end, hint=hint))

    def warn(self, node: Node, message: str) -> None:
        position = node.pos if node.pos >= 0 else None
        self.warnings.append(make_error(message, self.source, position, end=node.end if node.end >= 0 else None))

    # -- leaves -------------------------------------------------------------------------

    def visit_Literal(self, node: Literal) -> DataType:
        return node.dtype

    def visit_Column(self, node: Column) -> DataType:
        if self.schema is None:
            return _ANY
        field = self.schema.get(node.name)
        if field is None:
            if self.require_columns:
                error = ColumnNotFoundError(node.name, self.schema.names)
                if node.pos >= 0:
                    error.with_details(position=node.pos)
                self.errors.append(error)
            return _ANY
        return field.dtype

    def visit_Parameter(self, node: Parameter) -> DataType:
        self.error(node, f"parameter ${node.name} has no value", hint="pass params={...} when compiling")
        return _ANY

    # -- operators ----------------------------------------------------------------------

    def visit_Unary(self, node: Unary) -> DataType:
        operand = self.infer(node.operand)
        if operand in (_ANY, _NULL, DataType.INT, DataType.FLOAT, DataType.DECIMAL, DataType.DURATION):
            return operand
        if operand is _BOOL and node.op == "-":
            return DataType.INT
        self.error(node, f"unary {node.op!r} cannot be applied to {operand.value}")
        return _ANY

    def visit_Not(self, node: Not) -> DataType:
        operand = self.infer(node.operand)
        return _NULL if operand is _NULL else _BOOL

    def visit_BoolOp(self, node: BoolOp) -> DataType:
        for operand in node.operands:
            self.infer(operand)
        return _BOOL

    def visit_BinaryOp(self, node: BinaryOp) -> DataType:
        left = self.infer(node.left)
        right = self.infer(node.right)
        result = arithmetic_result(node.op, left, right)
        if result is None:
            self.error(
                node,
                f"operator {node.op!r} cannot be applied to {left.value} and {right.value}",
                hint="use cast(x as type) or '||' to concatenate text" if DataType.STRING in (left, right) else None,
            )
            return _ANY
        return result

    def visit_Comparison(self, node: Comparison) -> DataType:
        left = self.infer(node.left)
        right = self.infer(node.right)
        if not comparable(node.op, left, right):
            self.error(node, f"cannot compare {left.value} with {right.value} using {node.op!r}")
        elif node.op in ("=", "!=") and _equality_suspicious(left, right):
            outcome = "false" if node.op == "=" else "true"
            self.warn(node, f"comparing {left.value} with {right.value} is always {outcome}")
        return _BOOL

    def visit_IsNull(self, node: IsNull) -> DataType:
        self.infer(node.operand)
        return _BOOL

    def visit_IsBool(self, node: IsBool) -> DataType:
        self.infer(node.operand)
        return _BOOL

    def visit_IsDistinct(self, node: IsDistinct) -> DataType:
        self.infer(node.left)
        self.infer(node.right)
        return _BOOL

    def visit_InList(self, node: InList) -> DataType:
        operand = self.infer(node.operand)
        for item in node.items:
            item_type = self.infer(item)
            if _equality_suspicious(operand, item_type):
                self.warn(item, f"{item_type.value} value can never equal a {operand.value} operand")
        return _BOOL

    def visit_Between(self, node: Between) -> DataType:
        operand = self.infer(node.operand)
        for bound in (node.low, node.high):
            bound_type = self.infer(bound)
            if not comparable("<=", operand, bound_type):
                self.error(bound, f"cannot compare {operand.value} with {bound_type.value} in 'between'")
        return _BOOL

    def _pattern(self, node: Node, pattern: Node, kind: str) -> None:
        self.infer(node)
        pattern_type = self.infer(pattern)
        if pattern_type not in (DataType.STRING, _ANY, _NULL):
            self.error(pattern, f"{kind} pattern must be a string, got {pattern_type.value}")
        operand_type = self.types[id(node)]
        if operand_type in (DataType.LIST, DataType.MAP):
            self.error(node, f"{kind} cannot be applied to a {operand_type.value} value")

    def visit_Like(self, node: Like) -> DataType:
        self._pattern(node.operand, node.pattern, "like")
        return _BOOL

    def visit_RegexMatch(self, node: RegexMatch) -> DataType:
        self._pattern(node.operand, node.pattern, "regular expression")
        if isinstance(node.pattern, Literal) and isinstance(node.pattern.value, str):
            try:
                re.compile(node.pattern.value)
            except re.error as exc:
                self.error(node.pattern, f"invalid regular expression {node.pattern.value!r}: {exc}")
        return _BOOL

    # -- structured access ----------------------------------------------------------

    def visit_Member(self, node: Member) -> DataType:
        operand = self.infer(node.operand)
        if operand in (_ANY, _NULL):
            return operand
        if operand is DataType.MAP:
            return _ANY
        members = _TEMPORAL_MEMBERS.get(operand)
        if members is not None:
            if node.name in members:
                return DataType.FLOAT if node.name == "total_seconds" else DataType.INT
            self.error(node, f"{operand.value} values have no field {node.name!r}", hint="available: " + ", ".join(sorted(members)))
            return _ANY
        self.error(node, f"cannot read field {node.name!r} of a {operand.value} value")
        return _ANY

    def visit_Index(self, node: Index) -> DataType:
        operand = self.infer(node.operand)
        index = self.infer(node.index)
        if operand in (_ANY, _NULL):
            return operand
        if operand is DataType.MAP:
            return _ANY
        if operand in (DataType.LIST, DataType.STRING, DataType.BYTES):
            if index not in (DataType.INT, DataType.FLOAT, _ANY, _NULL):
                self.error(node.index, f"{operand.value} index must be an integer, got {index.value}")
            if operand is DataType.STRING:
                return DataType.STRING
            return DataType.INT if operand is DataType.BYTES else _ANY
        self.error(node, f"cannot index a {operand.value} value")
        return _ANY

    def visit_ListExpr(self, node: ListExpr) -> DataType:
        for item in node.items:
            self.infer(item)
        return DataType.LIST

    # -- calls, case, cast ---------------------------------------------------------------

    def visit_Call(self, node: Call) -> DataType:
        arg_types = [self.infer(arg) for arg in node.args]
        try:
            function = resolve(node.name)
        except ExpressionError as exc:
            self.error(node, exc.message)
            return _ANY
        if function is None:
            self.error(node, f"unknown function {node.name!r}", hint=did_you_mean(node.name, FUNCTIONS.names()))
            return _ANY
        problem = function.arity_error(len(node.args))
        if problem:
            self.error(node, problem, hint=function.signature())
            return _ANY
        for index, message in function.type_errors(arg_types):
            self.error(node.args[index], message, hint=function.signature())
        if function.validator is not None:
            constants: list[Any] = [arg.value if isinstance(arg, Literal) else UNKNOWN for arg in node.args]
            problem = function.validator(constants)
            if problem:
                self.error(node, problem)
        if function.propagate_nulls and _NULL in arg_types:
            return _NULL
        return function.return_type(arg_types)

    def visit_When(self, node: When) -> DataType:
        self.infer(node.condition)
        return self.infer(node.result)

    def visit_Case(self, node: Case) -> DataType:
        operand = self.infer(node.operand) if node.operand is not None else None
        result = _NULL
        for when in node.whens:
            condition = self.infer(when.condition)
            if operand is not None and _equality_suspicious(operand, condition):
                self.warn(when.condition, f"{condition.value} value can never equal a {operand.value} case operand")
            branch = self.infer(when.result)
            self.types[id(when)] = branch
            result = unify(result, branch)
        if node.default is not None:
            result = unify(result, self.infer(node.default))
        return result

    def visit_Cast(self, node: Cast) -> DataType:
        source = self.infer(node.operand)
        if source is not _ANY and not can_cast(source, node.target) and not node.safe:
            self.error(node, f"cannot cast {source.value} to {node.target.value}", hint="use try_cast to get null instead")
        return node.target

    def generic_visit(self, node: Node, *args: Any, **kwargs: Any) -> DataType:
        for child in node.children():
            self.infer(child)
        return _ANY


def check(node: Node, schema: Schema | None = None, *, source: str | None = None, require_columns: bool = True) -> TypeReport:
    """Type check ``node`` and return a :class:`TypeReport`."""
    return TypeChecker(schema, source=source, require_columns=require_columns).check(node)


def infer_type(node: Node, schema: Schema | None = None) -> DataType:
    """Inferred output type of ``node``; raises the first error found."""
    report = check(node, schema)
    report.raise_first()
    return report.output_type
