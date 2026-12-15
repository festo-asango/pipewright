"""Aggregate accumulators shared by group-by transforms and the SQL engine.

Each aggregate is an :class:`Accumulator` subclass registered in
:data:`~pipewright.core.registry.AGGREGATES`.  Accumulators ignore nulls
(except ``count_all``), can be merged for parallel/partial aggregation and
produce ``None`` when they have seen no values.
"""

from __future__ import annotations

import abc
import math
from collections import Counter
from typing import Any, ClassVar, Iterable

from .errors import ConfigError
from .registry import AGGREGATES
from .table import hashable
from .types import DataType, compare_values, is_null


class Accumulator(abc.ABC):
    """Incremental aggregate state."""

    name: ClassVar[str] = ""
    #: Result type given the input column type (``None`` = same as input).
    result_type: ClassVar[DataType | None] = None
    skips_nulls: ClassVar[bool] = True

    def add(self, value: Any) -> None:
        if self.skips_nulls and is_null(value):
            return
        self._add(value)

    def add_many(self, values: Iterable[Any]) -> "Accumulator":
        for value in values:
            self.add(value)
        return self

    @abc.abstractmethod
    def _add(self, value: Any) -> None: ...

    @abc.abstractmethod
    def result(self) -> Any: ...

    @abc.abstractmethod
    def merge(self, other: "Accumulator") -> None: ...

    @classmethod
    def output_type(cls, input_type: DataType) -> DataType:
        return cls.result_type or input_type


@AGGREGATES.register("count")
class Count(Accumulator):
    """Number of non-null values."""

    result_type = DataType.INT

    def __init__(self) -> None:
        self.n = 0

    def _add(self, value: Any) -> None:
        self.n += 1

    def result(self) -> int:
        return self.n

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, Count)
        self.n += other.n
