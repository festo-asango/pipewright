"""Window functions computed over ordered partitions.

A :class:`Window` evaluates named functions for every row, looking at the
other rows of its partition (rows sharing the ``partition_by`` values) in
``order_by`` order.  The output keeps the input row order and appends (or
replaces) one column per function.

Function syntax (string form)::

    row_number()  rank()  dense_rank()  percent_rank()  cume_dist()  ntile(4)
    lag(amount)  lag(amount, 2, 0)  lead(amount, 1)
    first_value(amount)  last_value(amount)  nth_value(amount, 3)
    diff(amount)  pct_change(amount, 1)
    cum_sum(amount)  cum_mean(amount)  cum_max(amount)  cum_count(*)   (also cumsum, cummax...)
    rolling_mean(amount, 7)  rolling_sum(amount, 3, 2)   (window size, min_periods)
    sum(amount)  avg(amount)  percentile(amount, 0.9)    (aggregate over the whole partition)

Rolling windows cover the current row and the ``size - 1`` preceding rows;
``min_periods`` (default 1) is the number of non-null values required for a
result.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any, Callable, Mapping, Sequence

from ..core.aggregates import Accumulator
from ..core.errors import NotFoundError, TransformError
from ..core.registry import AGGREGATES, TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, is_null
from .base import TableTransform, as_list, check_choice, check_int, infer_dtype
from .calls import CallSpec, parse_call
from .exprs import RowExpr, resolve
from .sort import SortSpec, parse_sort_keys, sort_key_function

_RANKING = ("row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile")
_OFFSET = ("lag", "lead", "diff", "pct_change")
_VALUE = ("first_value", "last_value", "nth_value")
_INT_RESULTS = ("row_number", "rank", "dense_rank", "ntile")


@dataclasses.dataclass
class WindowFunction:
    """A parsed window function definition."""

    output: str
    kind: str  # one of _RANKING, _OFFSET, _VALUE, "cumulative", "rolling", "aggregate"
    column: str | None = None
    expr: RowExpr | None = None
    aggregate: str | None = None
    agg_options: dict[str, Any] = dataclasses.field(default_factory=dict)
    offset: int = 1
    default: Any = None
    size: int = 0
    min_periods: int = 1
    source: str = ""

    def bind(self, schema: Schema) -> "WindowFunction":
        if self.column is not None:
            schema.field(self.column)
        if self.expr is not None:
            return dataclasses.replace(self, expr=self.expr.bind(schema))
        return self

    def input_type(self, schema: Schema) -> DataType:
        if self.column is not None:
            return schema.field(self.column).dtype
        if self.expr is not None:
            return self.expr.output_type
        return DataType.INT

    def output_type(self, schema: Schema) -> DataType:
        if self.kind in _INT_RESULTS:
            return DataType.INT
        if self.kind in ("percent_rank", "cume_dist", "pct_change"):
            return DataType.FLOAT
        input_type = self.input_type(schema)
        if self.kind == "diff":
            return DataType.DURATION if input_type in (DataType.DATE, DataType.DATETIME) else input_type
        if self.kind in ("cumulative", "rolling", "aggregate"):
            assert self.aggregate is not None
            return AGGREGATES.get(self.aggregate).output_type(input_type)
        return input_type

    def values(self, rows: Sequence[Row]) -> list[Any]:
        if self.column is not None:
            return [row[self.column] for row in rows]
        if self.expr is not None:
            return [self.expr.evaluate(row) for row in rows]
        return [1] * len(rows)

    def new_accumulator(self) -> Accumulator:
        assert self.aggregate is not None
        try:
            return AGGREGATES.get(self.aggregate)(**self.agg_options)
        except TypeError as exc:
            raise TransformError(f"window function {self.output!r}: invalid options: {exc}") from exc


def _aggregate_name(name: str, output: str) -> str:
    try:
        return AGGREGATES.canonical_name(name)
    except NotFoundError as exc:
        raise TransformError(f"window function {output!r}: {exc.message}", details={"output": output}) from exc


def _target(call: CallSpec, output: str) -> tuple[str | None, RowExpr | None]:
    if not call.args or call.star:
        return None, None
    column = call.column_arg(0)
    if column is not None:
        return column, None
    return None, resolve(call.args[0], option=f"window function {output!r}")


def parse_window_function(output: str, spec: Any) -> WindowFunction:
    """Parse ``spec`` (a call string or a mapping with ``function`` and options)."""
    if isinstance(spec, WindowFunction):
        return spec
    if isinstance(spec, Mapping):
        allowed = {"function", "column", "args", "options", "default"}
        unknown = sorted(set(spec) - allowed)
        if unknown or "function" not in spec:
            raise TransformError(
                f"window function {output!r} needs 'function' and may have {', '.join(sorted(allowed - {'function'}))}",
                details={"unknown": unknown},
            )
        parts = [f"`{spec['column']}`"] if spec.get("column") else []
        parts.extend(_literal_text(arg) for arg in spec.get("args") or [])
        parsed = parse_window_function(output, f"{spec['function']}({', '.join(parts)})")
        parsed.agg_options.update(spec.get("options") or {})
        if "default" in spec:
            parsed.default = spec["default"]
        return parsed
    if not isinstance(spec, str):
        raise TransformError(f"window function {output!r} must be a string or mapping, got {spec!r}")
    call = parse_call(spec)
    if call.filter or call.distinct:
        raise TransformError(f"window function {output!r}: 'distinct' and 'filter' are not supported here")
    name = call.name
    column, expr = _target(call, output)
    if name in _RANKING:
        if name == "ntile":
            buckets = check_int(call.literal_arg(0), "ntile buckets", minimum=1)
            return WindowFunction(output, name, size=buckets or 1, source=spec)
        if call.args:
            raise TransformError(f"window function {output!r}: {name}() takes no arguments")
        return WindowFunction(output, name, source=spec)
    if name in _OFFSET or name in _VALUE:
        if column is None and expr is None:
            raise TransformError(f"window function {output!r}: {name} needs a column")
        if name == "nth_value":
            nth = check_int(call.literal_arg(1), "nth_value position", minimum=1)
            return WindowFunction(output, name, column, expr, offset=nth or 1, source=spec)
        offset = check_int(call.literal_arg(1, 1), f"{name} offset", minimum=0) if name in _OFFSET else 1
        default = call.literal_arg(2) if name in ("lag", "lead") else None
        return WindowFunction(output, name, column, expr, offset=offset or 0, default=default, source=spec)
    for prefix, kind in (("cum_", "cumulative"), ("cum", "cumulative"), ("running_", "cumulative"), ("rolling_", "rolling")):
        if name.startswith(prefix) and len(name) > len(prefix):
            aggregate = _aggregate_name(name[len(prefix):], output)
            if aggregate == "count" and column is None and expr is None:
                aggregate = "count_all"
            if kind == "cumulative":
                options = _agg_options(aggregate, call.literal_args(1), output)
                return WindowFunction(output, kind, column, expr, aggregate, options, source=spec)
            size = check_int(call.literal_arg(1), "rolling window size", minimum=1)
            min_periods = check_int(call.literal_arg(2, 1), "rolling min_periods", minimum=0)
            options = _agg_options(aggregate, call.literal_args(3), output)
            return WindowFunction(output, kind, column, expr, aggregate, options, size=size or 1, min_periods=min_periods or 0, source=spec)
    aggregate = _aggregate_name(name, output)
    if aggregate == "count" and column is None and expr is None:
        aggregate = "count_all"
    options = _agg_options(aggregate, call.literal_args(1), output)
    return WindowFunction(output, "aggregate", column, expr, aggregate, options, source=spec)


def _literal_text(value: Any) -> str:
    """Render a Python literal in call syntax (for mapping-form specs)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    raise TransformError(f"window function arguments must be literals, got {value!r}")


def _agg_options(aggregate: str, args: list[Any], output: str) -> dict[str, Any]:
    if not args:
        return {}
    params = list(inspect.signature(AGGREGATES.get(aggregate).__init__).parameters)[1:]
    if len(args) > len(params):
        raise TransformError(f"window function {output!r}: too many arguments for {aggregate}")
    return dict(zip(params, args))


# -- per-partition evaluation -------------------------------------------------


def _peer_groups(keys: Sequence[tuple]) -> list[tuple[int, int]]:
    """``(start, end)`` index ranges of consecutive equal order keys."""
    groups: list[tuple[int, int]] = []
    start = 0
    for i in range(1, len(keys) + 1):
        if i == len(keys) or keys[i] != keys[start]:
            groups.append((start, i))
            start = i
    return groups


def _ranking(kind: str, keys: Sequence[tuple], buckets: int) -> list[Any]:
    n = len(keys)
    if kind == "row_number":
        return list(range(1, n + 1))
    if kind == "ntile":
        size, extra = divmod(n, buckets)
        result: list[Any] = []
        for bucket in range(buckets):
            result.extend([bucket + 1] * (size + (1 if bucket < extra else 0)))
        return result
    result = [None] * n
    for dense, (start, end) in enumerate(_peer_groups(keys), start=1):
        for i in range(start, end):
            if kind == "rank":
                result[i] = start + 1
            elif kind == "dense_rank":
                result[i] = dense
            elif kind == "percent_rank":
                result[i] = start / (n - 1) if n > 1 else 0.0
            else:  # cume_dist
                result[i] = end / n
    return result


def _offset(fn: WindowFunction, values: list[Any]) -> list[Any]:
    n = len(values)
    out: list[Any] = []
    for i, value in enumerate(values):
        j = i + fn.offset if fn.kind == "lead" else i - fn.offset
        other = values[j] if 0 <= j < n else None
        if fn.kind in ("lag", "lead"):
            out.append(other if 0 <= j < n else fn.default)
        elif is_null(value) or is_null(other):
            out.append(None)
        elif fn.kind == "diff":
            out.append(_safe(lambda: value - other, fn, i))
        else:
            out.append(None if other == 0 else _safe(lambda: (value - other) / other, fn, i))
    return out


def _safe(compute: Callable[[], Any], fn: WindowFunction, index: int) -> Any:
    try:
        return compute()
    except TypeError as exc:
        raise TransformError(f"window function {fn.output!r} failed at partition row {index}: {exc}") from exc


def _evaluate(fn: WindowFunction, rows: Sequence[Row], keys: Sequence[tuple]) -> list[Any]:
    if fn.kind in _RANKING:
        return _ranking(fn.kind, keys, fn.size)
    values = fn.values(rows)
    if fn.kind in _OFFSET:
        return _offset(fn, values)
    n = len(values)
    if fn.kind == "first_value":
        return [values[0]] * n if n else []
    if fn.kind == "last_value":
        return [values[-1]] * n if n else []
    if fn.kind == "nth_value":
        return [values[fn.offset - 1] if fn.offset <= n else None] * n
    if fn.kind == "cumulative":
        accumulator = fn.new_accumulator()
        out = []
        for value in values:
            accumulator.add(value)
            out.append(accumulator.result())
        return out
    if fn.kind == "rolling":
        out = []
        for i in range(n):
            window = values[max(0, i - fn.size + 1) : i + 1]
            if sum(not is_null(v) for v in window) < fn.min_periods:
                out.append(None)
                continue
            out.append(fn.new_accumulator().add_many(window).result())
        return out
    total = fn.new_accumulator().add_many(values).result()
    return [total] * n


@TRANSFORMS.register("window", aliases=("window_functions",))
class Window(TableTransform):
    """Compute window functions over partitions (see module docstring).

    Options:
        functions: mapping of output column -> function spec.
        partition_by: column(s) defining partitions (default: whole table).
        order_by: sort keys inside each partition (``"ts"``, ``"ts desc"``...).
        descending: default direction for ``order_by`` keys.
        nulls: null placement for ``order_by`` (``auto``, ``first``, ``last``).
    """

    name = "window"

    def __init__(
        self,
        functions: Mapping[str, Any],
        partition_by: str | Sequence[str] | None = None,
        order_by: Any = None,
        descending: bool | Sequence[bool] = False,
        nulls: str = "auto",
    ) -> None:
        if not isinstance(functions, Mapping) or not functions:
            raise TransformError("window needs a non-empty mapping of output -> function")
        self.functions = dict(functions)
        self.parsed = [parse_window_function(output, spec) for output, spec in functions.items()]
        self.partition_by = as_list(partition_by, "partition_by")
        self.order_by = order_by
        self.descending = descending
        self.nulls = check_choice(nulls, ("auto", "first", "last"), "nulls")
        self.sort_keys: list[SortSpec] = parse_sort_keys(order_by, descending, self.nulls)

    def output_schema(self, input_schema: Schema) -> Schema:
        input_schema.require(self.partition_by)
        for key in self.sort_keys:
            key.bind(input_schema)
        schema = input_schema
        for fn in self.parsed:
            bound = fn.bind(input_schema)
            existing = schema.get(fn.output)
            dtype = bound.output_type(input_schema)
            field = existing.with_type(dtype).with_nullable(True) if existing else Field(fn.output, dtype)
            schema = schema.replace(field)
        return schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        functions = [fn.bind(table.schema) for fn in self.parsed]
        keys = [key.bind(table.schema) for key in self.sort_keys]
        sort_key = sort_key_function(keys) if keys else None
        order_getters = [key.value_getter() for key in keys]
        rows = table.rows
        partitions: dict[tuple, list[int]] = {}
        for index, row in enumerate(rows):
            partitions.setdefault(tuple(hashable(row[c]) for c in self.partition_by), []).append(index)
        results: list[list[Any]] = [[None] * len(rows) for _ in functions]
        for indices in partitions.values():
            if sort_key is not None:
                indices = sorted(indices, key=lambda i: sort_key(rows[i]))
            members = [rows[i] for i in indices]
            peer_keys = [tuple(hashable(get(row)) for get in order_getters) for row in members]
            for column, fn in zip(results, functions):
                for i, value in zip(indices, _evaluate(fn, members, peer_keys)):
                    column[i] = value
        output_rows = []
        for index, row in enumerate(rows):
            new_row = dict(row)
            for fn, column in zip(functions, results):
                new_row[fn.output] = column[index]
            output_rows.append(new_row)
        fields = []
        produced = {fn.output: column for fn, column in zip(functions, results)}
        for field in schema:
            if field.name in produced and field.dtype is DataType.ANY:
                field = field.with_type(infer_dtype(produced[field.name]))
            fields.append(field)
        schema = Schema(fields)
        order = schema.names
        return Table(schema, [{n: r[n] for n in order} for r in output_rows], validate=False)


class _WindowShortcut(TableTransform):
    """Base for single-purpose transforms that delegate to :class:`Window`."""

    _window: Window

    def process(self, table: Table, ctx: Any = None) -> Table:
        return self._window.process(table, ctx)

    def output_schema(self, input_schema: Schema) -> Schema:
        return self._window.output_schema(input_schema)


@TRANSFORMS.register("row_number")
class RowNumber(_WindowShortcut):
    """Number rows 1..n within each partition, in ``order_by`` order."""

    name = "row_number"

    def __init__(self, output: str = "row_number", partition_by: Any = None, order_by: Any = None, descending: bool = False) -> None:
        self.output, self.partition_by, self.order_by, self.descending = output, partition_by, order_by, descending
        self._window = Window({output: "row_number()"}, partition_by, order_by, descending)


@TRANSFORMS.register("rank")
class Rank(_WindowShortcut):
    """Rank rows within partitions.

    ``method`` is ``rank`` (gaps after ties), ``dense`` (no gaps),
    ``percent`` (0..1), ``cume_dist`` or ``row_number``.
    """

    name = "rank"
    _METHODS = {"rank": "rank", "dense": "dense_rank", "percent": "percent_rank", "cume_dist": "cume_dist", "row_number": "row_number"}

    def __init__(
        self,
        order_by: Any,
        output: str = "rank",
        method: str = "rank",
        partition_by: Any = None,
        descending: bool = False,
    ) -> None:
        self.order_by, self.output, self.partition_by, self.descending = order_by, output, partition_by, descending
        self.method = check_choice(method, self._METHODS, "method")
        self._window = Window({output: f"{self._METHODS[self.method]}()"}, partition_by, order_by, descending)


@TRANSFORMS.register("shift", aliases=("lag",))
class Shift(_WindowShortcut):
    """Copy values from ``periods`` rows earlier (positive) or later (negative).

    Output columns are named ``<column><suffix>``; ``fill`` replaces values
    shifted in from outside the partition.
    """

    name = "shift"

    def __init__(
        self,
        columns: str | Sequence[str],
        periods: int = 1,
        suffix: str = "_prev",
        fill: Any = None,
        partition_by: Any = None,
        order_by: Any = None,
    ) -> None:
        self.columns = as_list(columns, "columns", allow_empty=False)
        self.periods = check_int(periods, "periods", minimum=None)
        self.suffix, self.fill, self.partition_by, self.order_by = suffix, fill, partition_by, order_by
        function = "lag" if (self.periods or 0) >= 0 else "lead"
        specs = {
            f"{c}{suffix}": {"function": function, "column": c, "args": [abs(self.periods or 0)], "default": fill}
            for c in self.columns
        }
        self._window = Window(specs, partition_by, order_by)


@TRANSFORMS.register("cumulative", aliases=("running",))
class Cumulative(_WindowShortcut):
    """Running aggregates such as cumulative sums; outputs ``<column>_cum_<op>``."""

    name = "cumulative"

    def __init__(self, columns: str | Sequence[str], ops: str | Sequence[str] = "sum", partition_by: Any = None, order_by: Any = None) -> None:
        self.columns = as_list(columns, "columns", allow_empty=False)
        self.ops = as_list(ops, "ops", allow_empty=False)
        self.partition_by, self.order_by = partition_by, order_by
        specs = {f"{c}_cum_{op}": f"cum_{op}(`{c}`)" for c in self.columns for op in self.ops}
        self._window = Window(specs, partition_by, order_by)


@TRANSFORMS.register("rolling", aliases=("moving",))
class Rolling(_WindowShortcut):
    """Aggregates over the last ``size`` rows; outputs ``<column>_rolling_<op>``."""

    name = "rolling"

    def __init__(
        self,
        columns: str | Sequence[str],
        size: int,
        ops: str | Sequence[str] = "mean",
        min_periods: int = 1,
        partition_by: Any = None,
        order_by: Any = None,
    ) -> None:
        self.columns = as_list(columns, "columns", allow_empty=False)
        self.size = check_int(size, "size", minimum=1)
        self.ops = as_list(ops, "ops", allow_empty=False)
        self.min_periods = check_int(min_periods, "min_periods", minimum=0)
        self.partition_by, self.order_by = partition_by, order_by
        specs = {
            f"{c}_rolling_{op}": f"rolling_{op}(`{c}`, {self.size}, {self.min_periods})" for c in self.columns for op in self.ops
        }
        self._window = Window(specs, partition_by, order_by)
