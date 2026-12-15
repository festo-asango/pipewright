"""Date and time functions.

Registers ``EXTRACT``/``DATE_PART``, ``DATE_TRUNC``, the ``YEAR()`` family,
``CURRENT_DATE``/``NOW()``, ``DATE()``, ``DATE_ADD`` and ``DATE_DIFF`` in the
builtin function table.  Arguments may be dates, timestamps or ISO strings.
"""

from __future__ import annotations

import calendar
import datetime as _dt
from typing import Any

from ..core.errors import QueryError, TypeCoercionError
from ..core.types import DataType, parse_date, parse_datetime
from .functions import sql_function

__all__ = ["add_months"]

def _temporal(value: Any, fn: str) -> _dt.date | _dt.time:
    if isinstance(value, (_dt.date, _dt.time)):
        return value
    if isinstance(value, str):
        has_time = ":" in value
        for parser in (parse_datetime, parse_date) if has_time else (parse_date, parse_datetime):
            try:
                return parser(value)
            except TypeCoercionError:
                continue
    raise QueryError(f"{fn}() expects a date or timestamp, got {value!r}")


_FIELDS: dict[str, Any] = {
    "year": lambda v: v.year,
    "month": lambda v: v.month,
    "day": lambda v: v.day,
    "hour": lambda v: v.hour,
    "minute": lambda v: v.minute,
    "second": lambda v: v.second + v.microsecond / 1_000_000 if v.microsecond else v.second,
    "quarter": lambda v: (v.month - 1) // 3 + 1,
    "week": lambda v: v.isocalendar()[1],
    "dow": lambda v: (v.weekday() + 1) % 7,
    "isodow": lambda v: v.isoweekday(),
    "doy": lambda v: v.timetuple().tm_yday,
}
_FIELD_ALIASES = {
    "years": "year", "months": "month", "days": "day", "hours": "hour", "minutes": "minute",
    "seconds": "second", "dayofweek": "dow", "weekday": "dow", "dayofyear": "doy", "weeks": "week",
    "quarters": "quarter",
}


def _field_name(field: Any) -> str:
    name = str(field).strip().lower()
    name = _FIELD_ALIASES.get(name, name)
    if name not in _FIELDS:
        raise QueryError(f"unknown date part {field!r}; expected one of {', '.join(sorted(_FIELDS))}")
    return name


@sql_function("date_part", "extract", returns=DataType.ANY)
def _date_part(field: Any, value: Any) -> Any:
    name = _field_name(field)
    moment = _temporal(value, "date_part")
    try:
        return _FIELDS[name](moment)
    except AttributeError:
        raise QueryError(f"date part {name!r} is not available for {type(moment).__name__} values") from None


def _part(name: str, *aliases: str) -> None:
    def impl(value: Any) -> Any:
        return _date_part(name, value)

    sql_function(name, *aliases, returns=DataType.INT)(impl)


for _field, _aliases in (
    ("year", ()), ("month", ()), ("day", ("dayofmonth",)), ("hour", ()), ("minute", ()),
    ("quarter", ()), ("week", ("weekofyear",)), ("dow", ("dayofweek",)), ("doy", ("dayofyear",)),
):
    _part(_field, *_aliases)


@sql_function("second", returns=DataType.INT)
def _second(value: Any) -> int:
    return _temporal(value, "second").second  # type: ignore[union-attr]


_TRUNC_UNITS = ("second", "minute", "hour", "day", "week", "month", "quarter", "year")


@sql_function("date_trunc", returns=lambda types: types[1] if len(types) > 1 else DataType.ANY)
def _date_trunc(unit: Any, value: Any) -> Any:
    name = _FIELD_ALIASES.get(str(unit).strip().lower(), str(unit).strip().lower())
    if name not in _TRUNC_UNITS:
        raise QueryError(f"unknown date_trunc unit {unit!r}; expected one of {', '.join(_TRUNC_UNITS)}")
    moment = _temporal(value, "date_trunc")
    if isinstance(moment, _dt.time):
        raise QueryError("date_trunc() expects a date or timestamp")
    is_datetime = isinstance(moment, _dt.datetime)
    if name in ("second", "minute", "hour"):
        if not is_datetime:
            return moment
        if name == "second":
            return moment.replace(microsecond=0)
        if name == "minute":
            return moment.replace(second=0, microsecond=0)
        return moment.replace(minute=0, second=0, microsecond=0)
    day = moment.date() if is_datetime else moment  # type: ignore[union-attr]
    if name == "week":
        day = day - _dt.timedelta(days=day.weekday())
    elif name == "month":
        day = day.replace(day=1)
    elif name == "quarter":
        day = day.replace(month=(day.month - 1) // 3 * 3 + 1, day=1)
    elif name == "year":
        day = day.replace(month=1, day=1)
    if is_datetime:
        return _dt.datetime(day.year, day.month, day.day, tzinfo=moment.tzinfo)  # type: ignore[union-attr]
    return day


@sql_function("current_date", "today", deterministic=False, returns=DataType.DATE)
def _current_date() -> _dt.date:
    return _dt.date.today()


@sql_function("current_timestamp", "now", "localtimestamp", deterministic=False, returns=DataType.DATETIME)
def _now() -> _dt.datetime:
    return _dt.datetime.now()


@sql_function("date", returns=DataType.DATE)
def _date(value: Any) -> _dt.date:
    moment = _temporal(value, "date")
    if isinstance(moment, _dt.datetime):
        return moment.date()
    if isinstance(moment, _dt.date):
        return moment
    raise QueryError(f"date() cannot convert {value!r}")


def add_months(value: _dt.date, months: int) -> _dt.date:
    """Shift by whole months, clamping the day to the target month's length."""
    index = value.year * 12 + value.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    if not 1 <= year <= 9999:
        raise QueryError(f"date out of range after adding {months} month(s) to {value}")
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


@sql_function("date_add", "dateadd", returns=lambda types: types[0] if types else DataType.ANY)
def _date_add(value: Any, amount: Any, unit: Any = "day") -> Any:
    moment = _temporal(value, "date_add")
    if isinstance(moment, _dt.time):
        raise QueryError("date_add() expects a date or timestamp")
    name = _FIELD_ALIASES.get(str(unit).strip().lower(), str(unit).strip().lower())
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        raise QueryError(f"date_add() amount must be a number, got {amount!r}")
    if name in ("month", "quarter", "year"):
        if amount != int(amount):
            raise QueryError(f"date_add() needs a whole number of {name}s")
        factor = {"month": 1, "quarter": 3, "year": 12}[name]
        return add_months(moment, int(amount) * factor)  # type: ignore[arg-type]
    if name not in ("microsecond", "millisecond", "second", "minute", "hour", "day", "week"):
        raise QueryError(f"unknown date_add unit {unit!r}")
    delta = _dt.timedelta(**{name + "s": amount})
    if not isinstance(moment, _dt.datetime) and delta % _dt.timedelta(days=1):
        moment = _dt.datetime(moment.year, moment.month, moment.day)
    return moment + delta


@sql_function("date_diff", "datediff", returns=DataType.INT)
def _date_diff(unit: Any, start: Any, end: Any) -> int:
    """Calendar boundaries crossed for month-based units, elapsed time otherwise."""
    first = _temporal(start, "date_diff")
    second = _temporal(end, "date_diff")
    if isinstance(first, _dt.time) or isinstance(second, _dt.time):
        raise QueryError("date_diff() expects dates or timestamps")
    name = _FIELD_ALIASES.get(str(unit).strip().lower(), str(unit).strip().lower())
    if name == "year":
        return second.year - first.year
    if name == "quarter":
        return (second.year * 4 + (second.month - 1) // 3) - (first.year * 4 + (first.month - 1) // 3)
    if name == "month":
        return (second.year - first.year) * 12 + second.month - first.month
    as_dt = [v if isinstance(v, _dt.datetime) else _dt.datetime(v.year, v.month, v.day) for v in (first, second)]
    seconds = (as_dt[1] - as_dt[0]).total_seconds()
    sizes = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800}
    if name not in sizes:
        raise QueryError(f"unknown date_diff unit {unit!r}")
    return int(seconds / sizes[name])
