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


@AGGREGATES.register("count_all", aliases=("count_star",))
class CountAll(Count):
    """Number of rows, including nulls."""

    skips_nulls = False


@AGGREGATES.register("sum")
class Sum(Accumulator):
    def __init__(self) -> None:
        self.total: Any = None

    def _add(self, value: Any) -> None:
        self.total = value if self.total is None else self.total + value

    def result(self) -> Any:
        return self.total

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, Sum)
        if other.total is not None:
            self._add(other.total)


@AGGREGATES.register("product")
class Product(Accumulator):
    def __init__(self) -> None:
        self.value: Any = None

    def _add(self, value: Any) -> None:
        self.value = value if self.value is None else self.value * value

    def result(self) -> Any:
        return self.value

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, Product)
        if other.value is not None:
            self._add(other.value)


@AGGREGATES.register("avg", aliases=("mean", "average"))
class Mean(Accumulator):
    result_type = DataType.FLOAT

    def __init__(self) -> None:
        self.n = 0
        self.total = 0.0

    def _add(self, value: Any) -> None:
        self.n += 1
        self.total += float(value)

    def result(self) -> float | None:
        return self.total / self.n if self.n else None

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, Mean)
        self.n += other.n
        self.total += other.total


class _Extreme(Accumulator):
    direction: ClassVar[int] = 1

    def __init__(self) -> None:
        self.value: Any = None
        self.seen = False

    def _add(self, value: Any) -> None:
        if not self.seen or compare_values(value, self.value) * self.direction > 0:
            self.value = value
            self.seen = True

    def result(self) -> Any:
        return self.value

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, _Extreme)
        if other.seen:
            self._add(other.value)


@AGGREGATES.register("min")
class Min(_Extreme):
    direction = -1


@AGGREGATES.register("max")
class Max(_Extreme):
    direction = 1


@AGGREGATES.register("first")
class First(Accumulator):
    def __init__(self) -> None:
        self.value: Any = None
        self.seen = False

    def _add(self, value: Any) -> None:
        if not self.seen:
            self.value, self.seen = value, True

    def result(self) -> Any:
        return self.value

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, First)
        if not self.seen and other.seen:
            self.value, self.seen = other.value, True


@AGGREGATES.register("last")
class Last(First):
    def _add(self, value: Any) -> None:
        self.value, self.seen = value, True

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, Last)
        if other.seen:
            self.value, self.seen = other.value, True


@AGGREGATES.register("count_distinct", aliases=("nunique",))
class CountDistinct(Accumulator):
    result_type = DataType.INT

    def __init__(self) -> None:
        self.values: set[Any] = set()

    def _add(self, value: Any) -> None:
        self.values.add(hashable(value))

    def result(self) -> int:
        return len(self.values)

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, CountDistinct)
        self.values |= other.values


class _Collecting(Accumulator):
    def __init__(self) -> None:
        self.values: list[Any] = []

    def _add(self, value: Any) -> None:
        self.values.append(value)

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, _Collecting)
        self.values.extend(other.values)


@AGGREGATES.register("median")
class Median(_Collecting):
    result_type = DataType.FLOAT

    def result(self) -> float | None:
        return percentile(self.values, 0.5)


@AGGREGATES.register("percentile", aliases=("quantile",))
class Percentile(_Collecting):
    """Linear-interpolated percentile; ``q`` is in ``[0, 1]``."""

    result_type = DataType.FLOAT

    def __init__(self, q: float = 0.5) -> None:
        super().__init__()
        if not 0.0 <= float(q) <= 1.0:
            raise ConfigError("percentile q must be between 0 and 1", details={"q": q})
        self.q = float(q)

    def result(self) -> float | None:
        return percentile(self.values, self.q)


@AGGREGATES.register("variance", aliases=("var", "var_samp"))
class Variance(Accumulator):
    """Sample variance using Welford's online algorithm (mergeable)."""

    result_type = DataType.FLOAT
    ddof: ClassVar[int] = 1

    def __init__(self) -> None:
        self.n = 0
        self.mean = 0.0
        self.m2 = 0.0

    def _add(self, value: Any) -> None:
        x = float(value)
        self.n += 1
        delta = x - self.mean
        self.mean += delta / self.n
        self.m2 += delta * (x - self.mean)

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, Variance)
        if other.n == 0:
            return
        if self.n == 0:
            self.n, self.mean, self.m2 = other.n, other.mean, other.m2
            return
        n = self.n + other.n
        delta = other.mean - self.mean
        self.m2 += other.m2 + delta * delta * self.n * other.n / n
        self.mean += delta * other.n / n
        self.n = n

    def result(self) -> float | None:
        if self.n <= self.ddof:
            return None
        return self.m2 / (self.n - self.ddof)


@AGGREGATES.register("var_pop")
class PopulationVariance(Variance):
    ddof = 0


@AGGREGATES.register("stddev", aliases=("std", "stddev_samp"))
class StdDev(Variance):
    def result(self) -> float | None:
        var = super().result()
        return None if var is None else math.sqrt(var)


@AGGREGATES.register("stddev_pop")
class PopulationStdDev(PopulationVariance):
    def result(self) -> float | None:
        var = super().result()
        return None if var is None else math.sqrt(var)


@AGGREGATES.register("mode")
class Mode(Accumulator):
    """Most frequent value; ties resolve to the value seen first."""

    def __init__(self) -> None:
        self.counts: Counter[Any] = Counter()
        self.order: dict[Any, int] = {}

    def _add(self, value: Any) -> None:
        key = hashable(value)
        self.counts[key] += 1
        self.order.setdefault(key, len(self.order))

    def result(self) -> Any:
        if not self.counts:
            return None
        return min(self.counts, key=lambda k: (-self.counts[k], self.order[k]))

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, Mode)
        for key, count in other.counts.items():
            self.counts[key] += count
            self.order.setdefault(key, len(self.order))


@AGGREGATES.register("list", aliases=("collect", "array_agg"))
class CollectList(_Collecting):
    result_type = DataType.LIST

    def result(self) -> list[Any]:
        return list(self.values)


@AGGREGATES.register("set", aliases=("collect_set",))
class CollectSet(_Collecting):
    result_type = DataType.LIST

    def result(self) -> list[Any]:
        seen: set[Any] = set()
        out = []
        for value in self.values:
            key = hashable(value)
            if key not in seen:
                seen.add(key)
                out.append(value)
        return out


@AGGREGATES.register("string_agg", aliases=("join", "group_concat"))
class StringAgg(_Collecting):
    result_type = DataType.STRING

    def __init__(self, separator: str = ",") -> None:
        super().__init__()
        self.separator = separator

    def result(self) -> str | None:
        if not self.values:
            return None
        return self.separator.join(str(v) for v in self.values)


@AGGREGATES.register("bool_and", aliases=("all", "every"))
class BoolAnd(Accumulator):
    result_type = DataType.BOOL

    def __init__(self) -> None:
        self.value: bool | None = None

    def _add(self, value: Any) -> None:
        self.value = bool(value) if self.value is None else (self.value and bool(value))

    def result(self) -> bool | None:
        return self.value

    def merge(self, other: Accumulator) -> None:
        assert isinstance(other, BoolAnd)
        if other.value is not None:
            self._add(other.value)


@AGGREGATES.register("bool_or", aliases=("any",))
class BoolOr(BoolAnd):
    def _add(self, value: Any) -> None:
        self.value = bool(value) if self.value is None else (self.value or bool(value))


def percentile(values: Iterable[Any], q: float) -> float | None:
    """Linear interpolation between closest ranks (NumPy's default method)."""
    ordered = sorted(float(v) for v in values if not is_null(v))
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    position = q * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[int(position)]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def make_accumulator(name: str, **options: Any) -> Accumulator:
    """Instantiate the registered accumulator ``name`` with options."""
    cls = AGGREGATES.get(name)
    try:
        return cls(**options)
    except TypeError as exc:
        raise ConfigError(f"invalid options for aggregate {name!r}: {exc}") from exc


def aggregate(name: str, values: Iterable[Any], **options: Any) -> Any:
    """One-shot helper: ``aggregate("sum", [1, 2, 3]) == 6``."""
    return make_accumulator(name, **options).add_many(values).result()


def aggregate_output_type(name: str, input_type: DataType) -> DataType:
    return AGGREGATES.get(name).output_type(input_type)
