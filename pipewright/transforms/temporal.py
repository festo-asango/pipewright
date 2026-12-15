"""Date and time transforms: parts, truncation, shifting, parsing and differences."""

from __future__ import annotations

import calendar
import datetime as _dt
import re
from typing import Any, Callable, Mapping, Sequence

from ..core.errors import TransformError, TypeCoercionError
from ..core.registry import TRANSFORMS
from ..core.schema import Field, Schema
from ..core.table import Row, Table, hashable
from ..core.types import DataType, coerce, is_null, parse_duration
from .base import TableTransform, as_list, check_choice, incr_metric, make_table
from .columns import SelectorSpec, require_dtype, select_columns

_DATE_TYPES = (DataType.DATE, DataType.DATETIME)
_EPOCH = _dt.datetime(1970, 1, 1, tzinfo=_dt.timezone.utc)


def _as_datetime(value: _dt.date) -> _dt.datetime:
    return value if isinstance(value, _dt.datetime) else _dt.datetime(value.year, value.month, value.day)


def _epoch(value: _dt.date) -> float:
    moment = _as_datetime(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_dt.timezone.utc)
    return (moment - _EPOCH).total_seconds()


#: Extractable parts: name -> (function, result type, needs a time component).
DATE_PARTS: dict[str, tuple[Callable[[Any], Any], DataType, bool]] = {
    "year": (lambda d: d.year, DataType.INT, False),
    "quarter": (lambda d: (d.month - 1) // 3 + 1, DataType.INT, False),
    "month": (lambda d: d.month, DataType.INT, False),
    "month_name": (lambda d: calendar.month_name[d.month], DataType.STRING, False),
    "day": (lambda d: d.day, DataType.INT, False),
    "week": (lambda d: d.isocalendar()[1], DataType.INT, False),
    "iso_year": (lambda d: d.isocalendar()[0], DataType.INT, False),
    "weekday": (lambda d: d.weekday(), DataType.INT, False),
    "weekday_name": (lambda d: calendar.day_name[d.weekday()], DataType.STRING, False),
    "day_of_year": (lambda d: d.timetuple().tm_yday, DataType.INT, False),
    "is_weekend": (lambda d: d.weekday() >= 5, DataType.BOOL, False),
    "hour": (lambda d: d.hour, DataType.INT, True),
    "minute": (lambda d: d.minute, DataType.INT, True),
    "second": (lambda d: d.second, DataType.INT, True),
    "microsecond": (lambda d: d.microsecond, DataType.INT, True),
    "date": (lambda d: d.date() if isinstance(d, _dt.datetime) else d, DataType.DATE, False),
    "epoch": (_epoch, DataType.FLOAT, False),
}


@TRANSFORMS.register("date_parts", aliases=("extract_date_parts",))
class DateParts(TableTransform):
    """Extract calendar parts of a date/datetime column into new columns.

    Output columns are named ``<prefix><part>``; ``prefix`` defaults to
    ``"<column>_"``.  Time parts of plain dates are null.

    Options:
        column: the date or datetime column.
        parts: list of :data:`DATE_PARTS` names (``year``, ``quarter``,
            ``month``, ``week``, ``weekday``, ``hour``...).
        prefix: output name prefix.
    """

    name = "date_parts"

    def __init__(self, column: str, parts: str | Sequence[str] = ("year", "month", "day"), prefix: str | None = None) -> None:
        self.column = column
        self.parts = [check_choice(p, DATE_PARTS, "parts") for p in as_list(parts, "parts", allow_empty=False)]
        self.prefix = f"{column}_" if prefix is None else prefix

    def output_schema(self, input_schema: Schema) -> Schema:
        require_dtype(input_schema, self.column, _DATE_TYPES, "date_parts")
        schema = input_schema
        for part in self.parts:
            schema = schema.replace(Field(f"{self.prefix}{part}", DATE_PARTS[part][1]))
        return schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        extractors = [(f"{self.prefix}{p}", *DATE_PARTS[p]) for p in self.parts]
        names = schema.names
        rows: list[Row] = []
        for index, row in enumerate(table.rows):
            value = _temporal(row[self.column], self.column, index)
            out = dict(row)
            for name, extract, _, needs_time in extractors:
                if value is None or (needs_time and not isinstance(value, _dt.datetime)):
                    out[name] = None
                else:
                    out[name] = extract(value)
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)


def _temporal(value: Any, column: str, index: int) -> _dt.date | None:
    if is_null(value):
        return None
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, str):
        try:
            return coerce(value, DataType.DATETIME)
        except TypeCoercionError:
            pass
    raise TransformError(
        f"column {column!r} holds {value!r} on row {index}, which is not a date or datetime",
        details={"column": column, "row": index},
    )


TRUNCATE_UNITS = ("year", "quarter", "month", "week", "day", "hour", "minute", "second")


def truncate(value: _dt.date, unit: str, week_start: int = 0) -> _dt.date:
    """Truncate a date or datetime to the start of ``unit``."""
    if unit in ("year", "quarter", "month", "week", "day"):
        base = value.date() if isinstance(value, _dt.datetime) else value
        if unit == "year":
            day = base.replace(month=1, day=1)
        elif unit == "quarter":
            day = base.replace(month=(base.month - 1) // 3 * 3 + 1, day=1)
        elif unit == "month":
            day = base.replace(day=1)
        elif unit == "week":
            day = base - _dt.timedelta(days=(base.weekday() - week_start) % 7)
        else:
            day = base
        if isinstance(value, _dt.datetime):
            return _dt.datetime(day.year, day.month, day.day, tzinfo=value.tzinfo)
        return day
    if not isinstance(value, _dt.datetime):
        return value
    if unit == "hour":
        return value.replace(minute=0, second=0, microsecond=0)
    if unit == "minute":
        return value.replace(second=0, microsecond=0)
    return value.replace(microsecond=0)


class _TemporalColumns(TableTransform):
    """Shared plumbing: rewrite selected temporal columns in place or to ``<col><suffix>``."""

    columns: SelectorSpec
    suffix: str | None

    def _targets(self, schema: Schema) -> list[str]:
        if self.columns is None:
            names = [f.name for f in schema if f.dtype in _DATE_TYPES]
        else:
            names = select_columns(schema, self.columns, allow_empty=False)
        for name in names:
            require_dtype(schema, name, _DATE_TYPES, self.label)
        return names

    def output_schema(self, input_schema: Schema) -> Schema:
        schema = input_schema
        if self.suffix:
            for name in self._targets(input_schema):
                schema = schema.replace(input_schema.field(name).with_name(f"{name}{self.suffix}"))
        else:
            self._targets(input_schema)
        return schema

    def _rewrite(self, table: Table, fn: Callable[[_dt.date], _dt.date]) -> Table:
        targets = self._targets(table.schema)
        schema = self.output_schema(table.schema)
        names = schema.names
        rows: list[Row] = []
        for index, row in enumerate(table.rows):
            out = dict(row)
            for name in targets:
                value = _temporal(row[name], name, index)
                out[f"{name}{self.suffix}" if self.suffix else name] = None if value is None else fn(value)
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)


@TRANSFORMS.register("date_trunc", aliases=("truncate_time",))
class DateTrunc(_TemporalColumns):
    """Truncate dates/datetimes to the start of a period.

    Options:
        unit: ``year``, ``quarter``, ``month``, ``week``, ``day``, ``hour``,
            ``minute`` or ``second``.
        columns: selection spec (default: all date/datetime columns).
        week_start: first day of the week, 0 = Monday ... 6 = Sunday.
        suffix: write results to ``<column><suffix>`` instead of in place.
    """

    name = "date_trunc"

    def __init__(self, unit: str, columns: SelectorSpec = None, week_start: int = 0, suffix: str | None = None) -> None:
        self.unit = check_choice(unit, TRUNCATE_UNITS, "unit")
        self.columns = columns
        if week_start not in range(7):
            raise TransformError("date_trunc 'week_start' must be between 0 (Monday) and 6 (Sunday)")
        self.week_start = week_start
        self.suffix = suffix

    def process(self, table: Table, ctx: Any = None) -> Table:
        return self._rewrite(table, lambda value: truncate(value, self.unit, self.week_start))


_SHIFT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*([a-z]+)")
_SHIFT_UNITS: dict[str, tuple[str, int]] = {
    alias: target
    for aliases, target in (
        (("y", "yr", "yrs", "year", "years"), ("months", 12)),
        (("q", "quarter", "quarters"), ("months", 3)),
        (("mo", "mon", "month", "months"), ("months", 1)),
        (("w", "wk", "week", "weeks"), ("weeks", 1)),
        (("d", "day", "days"), ("days", 1)),
        (("h", "hr", "hour", "hours"), ("hours", 1)),
        (("m", "min", "minute", "minutes"), ("minutes", 1)),
        (("s", "sec", "second", "seconds"), ("seconds", 1)),
        (("ms", "millisecond", "milliseconds"), ("milliseconds", 1)),
    )
    for alias in aliases
}


def parse_shift(spec: Any) -> tuple[int, _dt.timedelta]:
    """Parse a shift into ``(months, timedelta)``.

    Accepts ``"1y 2mo -3d"``, ``"+2 weeks"``, ISO/clock durations understood
    by :func:`pipewright.core.types.parse_duration`, a ``timedelta``, a number
    of days, or a mapping such as ``{"months": 1, "days": -2}``.
    """
    if isinstance(spec, _dt.timedelta):
        return 0, spec
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return 0, _dt.timedelta(days=spec)
    if isinstance(spec, Mapping):
        months = int(spec.get("years", 0)) * 12 + int(spec.get("quarters", 0)) * 3 + int(spec.get("months", 0))
        rest = {k: v for k, v in spec.items() if k not in ("years", "quarters", "months")}
        try:
            return months, _dt.timedelta(**rest)
        except TypeError as exc:
            raise TransformError(f"invalid shift {dict(spec)!r}: {exc}") from None
    if isinstance(spec, str):
        text = spec.strip().lower()
        tokens = _SHIFT_RE.findall(text)
        if tokens and _SHIFT_RE.sub("", text).replace(",", "").strip() == "":
            months = 0
            delta = _dt.timedelta()
            for amount, unit in tokens:
                if unit not in _SHIFT_UNITS:
                    raise TransformError(f"unknown unit {unit!r} in shift {spec!r}", details={"shift": spec})
                field, factor = _SHIFT_UNITS[unit]
                if field == "months":
                    if float(amount) != int(float(amount)):
                        raise TransformError(f"month and year shifts must be whole numbers: {spec!r}")
                    months += int(float(amount)) * factor
                else:
                    delta += _dt.timedelta(**{field: float(amount) * factor})
            return months, delta
        try:
            return 0, parse_duration(spec)
        except TypeCoercionError:
            pass
    raise TransformError(f"cannot understand shift {spec!r}", details={"shift": repr(spec)})


def add_months(value: _dt.date, months: int) -> _dt.date:
    """Calendar month arithmetic, clamping the day (Jan 31 + 1 month = Feb 28/29)."""
    if not months:
        return value
    total = value.year * 12 + (value.month - 1) + months
    year, month = divmod(total, 12)
    day = min(value.day, calendar.monthrange(year, month + 1)[1])
    return value.replace(year=year, month=month + 1, day=day)


@TRANSFORMS.register("date_shift", aliases=("shift_time",))
class DateShift(_TemporalColumns):
    """Move dates/datetimes by a calendar-aware amount (see :func:`parse_shift`).

    Shifting a plain date by a sub-day amount keeps it a date (whole days only).
    """

    name = "date_shift"

    def __init__(self, by: Any, columns: SelectorSpec = None, suffix: str | None = None) -> None:
        self.by = by
        self.months, self.delta = parse_shift(by)
        self.columns = columns
        self.suffix = suffix

    def _shift(self, value: _dt.date) -> _dt.date:
        shifted = add_months(value, self.months)
        if isinstance(shifted, _dt.datetime):
            return shifted + self.delta
        return shifted + _dt.timedelta(days=self.delta.days)

    def process(self, table: Table, ctx: Any = None) -> Table:
        return self._rewrite(table, self._shift)


@TRANSFORMS.register("parse_dates", aliases=("to_datetime",))
class ParseDates(TableTransform):
    """Parse string columns into dates, datetimes or times.

    Options:
        columns: selection spec of string columns.
        formats: ``strptime`` formats tried in order before the built-in
            parsers (ISO 8601 and common layouts).
        kind: ``date``, ``datetime`` (default) or ``time``.
        on_error: ``raise`` (default), ``null`` or ``keep`` (keeps the text
            and types the column ``any``).
        formats_only: do not fall back to the built-in parsers.
        assume_utc: attach UTC to naive datetimes.
    """

    name = "parse_dates"

    def __init__(
        self,
        columns: SelectorSpec,
        formats: str | Sequence[str] | None = None,
        kind: str = "datetime",
        on_error: str = "raise",
        formats_only: bool = False,
        assume_utc: bool = False,
    ) -> None:
        self.columns = columns
        self.formats = as_list(formats, "formats")
        self.kind = check_choice(kind, ("date", "datetime", "time"), "kind")
        self.on_error = check_choice(on_error, ("raise", "null", "keep"), "on_error")
        self.formats_only = bool(formats_only)
        if self.formats_only and not self.formats:
            raise TransformError("parse_dates formats_only needs at least one format")
        self.assume_utc = bool(assume_utc)
        self._dtype = DataType.parse(self.kind)

    def parse(self, value: Any) -> Any:
        if is_null(value):
            return None
        if isinstance(value, (_dt.date, _dt.time)):
            return coerce(value, self._dtype)
        text = str(value).strip()
        result: Any = None
        for fmt in self.formats:
            try:
                result = _dt.datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if result is None:
            if self.formats_only:
                raise TypeCoercionError(value, self.kind, f"matches none of {self.formats}")
            result = coerce(text, DataType.TIME if self.kind == "time" else DataType.DATETIME)
        if self.kind == "date":
            return result.date() if isinstance(result, _dt.datetime) else result
        if self.kind == "time":
            return result.time() if isinstance(result, _dt.datetime) else result
        if self.assume_utc and result.tzinfo is None:
            result = result.replace(tzinfo=_dt.timezone.utc)
        return result

    def process(self, table: Table, ctx: Any = None) -> Table:
        targets = select_columns(table.schema, self.columns, allow_empty=False)
        rows: list[Row] = []
        failed: set[str] = set()
        failures = 0
        for index, row in enumerate(table.rows):
            out = dict(row)
            for name in targets:
                try:
                    out[name] = self.parse(row[name])
                except TypeCoercionError as exc:
                    if self.on_error == "raise":
                        raise TransformError(
                            f"parse_dates: column {name!r} row {index}: {exc.message}",
                            details={"column": name, "row": index, "value": row[name]},
                        ) from exc
                    failures += 1
                    failed.add(name)
                    out[name] = None if self.on_error == "null" else row[name]
            rows.append(out)
        incr_metric(ctx, f"transform.{self.label}.failures", failures)
        schema = Schema(
            f.with_type(DataType.ANY if f.name in failed and self.on_error == "keep" else self._dtype)
            if f.name in targets
            else f
            for f in table.schema
        )
        return Table(schema, rows, validate=False)

    def output_schema(self, input_schema: Schema) -> Schema:
        targets = select_columns(input_schema, self.columns, allow_empty=False)
        return Schema(f.with_type(self._dtype) if f.name in targets else f for f in input_schema)


DIFF_UNITS = ("days", "weeks", "hours", "minutes", "seconds", "months", "years")


def months_between(start: _dt.date, end: _dt.date) -> int:
    """Whole calendar months from ``start`` to ``end`` (negative if earlier)."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if months > 0 and add_months(start, months) > end:
        months -= 1
    elif months < 0 and add_months(start, months) < end:
        months += 1
    return months


@TRANSFORMS.register("date_diff", aliases=("datediff",))
class DateDiff(TableTransform):
    """Difference ``end - start`` between two temporal columns in a unit.

    ``days``/``weeks``/``hours``/``minutes``/``seconds`` give floats (use
    ``whole`` for truncated ints); ``months``/``years`` count whole
    calendar periods.
    """

    name = "date_diff"

    def __init__(self, start: str, end: str, output: str, unit: str = "days", whole: bool = False) -> None:
        self.start = start
        self.end = end
        self.output = output
        self.unit = check_choice(unit, DIFF_UNITS, "unit")
        self.whole = bool(whole)

    def _dtype(self) -> DataType:
        return DataType.INT if self.whole or self.unit in ("months", "years") else DataType.FLOAT

    def output_schema(self, input_schema: Schema) -> Schema:
        for name in (self.start, self.end):
            require_dtype(input_schema, name, _DATE_TYPES, "date_diff")
        return input_schema.replace(Field(self.output, self._dtype()))

    def _diff(self, start: _dt.date, end: _dt.date) -> float | int:
        if isinstance(start, _dt.datetime) != isinstance(end, _dt.datetime):
            start, end = _as_datetime(start), _as_datetime(end)
        if self.unit in ("months", "years"):
            months = months_between(start, end)
            return months if self.unit == "months" else int(months / 12)
        try:
            seconds = (end - start).total_seconds()
        except TypeError as exc:
            raise TransformError(f"date_diff cannot subtract {start!r} from {end!r}: {exc}") from exc
        divisor = {"days": 86400, "weeks": 604800, "hours": 3600, "minutes": 60, "seconds": 1}[self.unit]
        value = seconds / divisor
        return int(value) if self.whole else value

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        names = schema.names
        rows: list[Row] = []
        for index, row in enumerate(table.rows):
            start = _temporal(row[self.start], self.start, index)
            end = _temporal(row[self.end], self.end, index)
            out = dict(row)
            out[self.output] = None if start is None or end is None else self._diff(start, end)
            rows.append({n: out[n] for n in names})
        return Table(schema, rows, validate=False)


#: Series steps: unit -> (calendar months, fixed timedelta).
_STEP_UNITS: dict[str, tuple[int, _dt.timedelta]] = {
    "minute": (0, _dt.timedelta(minutes=1)),
    "hour": (0, _dt.timedelta(hours=1)),
    "day": (0, _dt.timedelta(days=1)),
    "week": (0, _dt.timedelta(weeks=1)),
    "month": (1, _dt.timedelta()),
    "quarter": (3, _dt.timedelta()),
    "year": (12, _dt.timedelta()),
}


@TRANSFORMS.register("fill_dates", aliases=("complete_dates",))
class FillDates(TableTransform):
    """Insert rows for missing periods so a date series has no gaps.

    For each partition the series runs from its first to its last value of
    ``column`` (or from ``start`` to ``end`` when given) in steps of
    ``every``.  Existing rows are kept as they are; inserted rows get the
    partition values, the date, and ``fill`` values (null elsewhere).
    Output is sorted by partition (first-seen) and date.

    Options:
        column: the date or datetime column.
        every: ``day`` (default), ``week``, ``month``, ``quarter``, ``year``,
            ``hour`` or ``minute``.
        partition_by: column(s) identifying independent series.
        start / end: optional fixed bounds for every partition.
        fill: mapping of column -> value for inserted rows.
    """

    name = "fill_dates"

    def __init__(
        self,
        column: str,
        every: str = "day",
        partition_by: str | Sequence[str] | None = None,
        start: Any = None,
        end: Any = None,
        fill: Mapping[str, Any] | None = None,
    ) -> None:
        self.column = column
        self.every = check_choice(every, _STEP_UNITS, "every")
        self.partition_by = as_list(partition_by, "partition_by")
        self.start, self.end = start, end
        self.fill = dict(fill or {})

    def output_schema(self, input_schema: Schema) -> Schema:
        require_dtype(input_schema, self.column, _DATE_TYPES, "fill_dates")
        input_schema.require([*self.partition_by, *self.fill])
        return input_schema

    def process(self, table: Table, ctx: Any = None) -> Table:
        schema = self.output_schema(table.schema)
        dtype = schema.field(self.column).dtype
        start = coerce(self.start, dtype) if self.start is not None else None
        end = coerce(self.end, dtype) if self.end is not None else None
        months, step = _STEP_UNITS[self.every]
        groups: dict[tuple, list[Row]] = {}
        for row in table.rows:
            groups.setdefault(tuple(hashable(row[c]) for c in self.partition_by), []).append(row)
        rows: list[Row] = []
        inserted = 0
        for members in groups.values():
            key = tuple(members[0][c] for c in self.partition_by)
            present = {row[self.column]: row for row in members if row[self.column] is not None}
            dates = sorted(present)
            first = start if start is not None else (dates[0] if dates else None)
            last = end if end is not None else (dates[-1] if dates else None)
            if first is None or last is None:
                rows.extend(members)
                continue
            current, count = first, 0
            while current <= last:
                if current in present:
                    rows.append(present.pop(current))
                else:
                    new_row = {name: None for name in schema.names}
                    new_row.update(self.fill)
                    new_row.update(zip(self.partition_by, key))
                    new_row[self.column] = current
                    rows.append(new_row)
                    inserted += 1
                count += 1
                current = add_months(first, months * count) if months else first + step * count
            rows.extend(present.values())
        incr_metric(ctx, f"transform.{self.label}.rows_inserted", inserted)
        return make_table(schema, rows)
