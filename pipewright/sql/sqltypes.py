"""SQL type names and static type inference for bound expressions.

:func:`resolve_type_name` maps the type names accepted in ``CAST`` and
``CREATE TABLE`` (``VARCHAR(20)``, ``DOUBLE PRECISION``, ``BIGINT`` ...)
to :class:`~pipewright.core.types.DataType`.

:func:`infer_type` predicts the logical type of a bound expression so that
plans can describe their output schema before any row is produced, which is
what ``CREATE TABLE AS`` and :meth:`SqlTransform.output_schema` rely on.
The prediction is best effort: when a type cannot be known statically the
result is ``ANY`` and the executor infers the column type from the data.
"""

from __future__ import annotations

import re
from typing import Sequence

from ..core.aggregates import aggregate_output_type
from ..core.errors import NotFoundError, QueryError, TypeCoercionError
from ..core.types import DataType, common_supertype
from .ast import (
    AggregateCall,
    ARITHMETIC_OPS,
    Between,
    BinaryOp,
    Case,
    Cast,
    FunctionCall,
    InList,
    InputRef,
    IsNull,
    Like,
    Literal,
    Node,
    OuterRef,
    SubqueryExpr,
    UnaryOp,
    WindowCall,
)
from .functions import lookup_function

__all__ = ["common_type", "infer_type", "resolve_type_name"]

_SIZE_RE = re.compile(r"\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\)\s*$")

_SQL_TYPES: dict[str, DataType] = {
    "double precision": DataType.FLOAT,
    "character varying": DataType.STRING,
    "char varying": DataType.STRING,
    "character": DataType.STRING,
    "timestamptz": DataType.DATETIME,
    "tinyint": DataType.INT,
    "float8": DataType.FLOAT,
}

_RANKING_TYPES = {
    "row_number": DataType.INT,
    "rank": DataType.INT,
    "dense_rank": DataType.INT,
}


def resolve_type_name(name: str) -> DataType:
    """Translate a SQL type name to a :class:`DataType`."""
    normalised = " ".join(_SIZE_RE.sub("", name).lower().split())
    if normalised in _SQL_TYPES:
        return _SQL_TYPES[normalised]
    try:
        return DataType.parse(normalised)
    except TypeCoercionError:
        raise QueryError(f"unknown type {name!r}") from None


def common_type(types: Sequence[DataType]) -> DataType:
    """Smallest type all of ``types`` widen to (``NULL`` types are ignored)."""
    result = DataType.NULL
    for dtype in types:
        result = common_supertype(result, dtype)
    return result


def _arithmetic_type(op: str, left: DataType, right: DataType) -> DataType:
    if left is DataType.NULL:
        return right if right.is_numeric else DataType.ANY
    if right is DataType.NULL:
        return left if left.is_numeric else DataType.ANY
    if left.is_numeric and right.is_numeric:
        return common_supertype(left, right)
    temporal = {DataType.DATE, DataType.DATETIME}
    if op == "-" and left in temporal and right in temporal:
        return DataType.INT if left is right is DataType.DATE else DataType.DURATION
    if op in ("+", "-") and left in temporal and right is DataType.INT:
        return left
    if op == "+" and right in temporal and left is DataType.INT:
        return right
    if op in ("+", "-") and left in temporal and right is DataType.DURATION:
        return left
    if op in ("+", "-") and left is DataType.DURATION and right is DataType.DURATION:
        return DataType.DURATION
    if op in ("*", "/") and left is DataType.DURATION and right.is_numeric:
        return DataType.DURATION
    return DataType.ANY
