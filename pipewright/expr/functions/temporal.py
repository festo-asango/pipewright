"""Date and time functions.

Temporal arguments accept ``date`` and ``datetime`` values, ISO-like strings
(parsed with pipewright's usual rules) and, where a timestamp is expected,
Unix epoch seconds.  Units are given as strings and may be singular, plural
or abbreviated: ``'microsecond'``, ``'millisecond'``, ``'second'``,
``'minute'``, ``'hour'``, ``'day'``, ``'week'``, ``'month'``, ``'quarter'``,
``'year'``.

``now()`` and ``today()`` use UTC and are not deterministic, so the optimizer
never folds them into constants.
"""

from __future__ import annotations

import calendar
import datetime as _dt
from typing import Any, Sequence

from ...core.errors import ExpressionError, TypeCoercionError
from ...core.types import DataType, parse_date, parse_datetime
from .base import constant_string, scalar

_UTC = _dt.timezone.utc
_EPOCH = _dt.datetime(1970, 1, 1, tzinfo=_UTC)

_UNIT_ALIASES: dict[str, str] = {}
for _canonical, _spellings in {
    "microsecond": ("microsecond", "microseconds", "us", "usec"),
    "millisecond": ("millisecond", "milliseconds", "ms", "msec"),
    "second": ("second", "seconds", "sec", "secs", "s"),
    "minute": ("minute", "minutes", "min", "mins"),
    "hour": ("hour", "hours", "hr", "hrs", "h"),
    "day": ("day", "days", "d"),
    "week": ("week", "weeks", "w"),
    "month": ("month", "months", "mon", "mons"),
    "quarter": ("quarter", "quarters", "q"),
    "year": ("year", "years", "yr", "yrs", "y"),
}.items():
    for _spelling in _spellings:
        _UNIT_ALIASES[_spelling] = _canonical

_FIXED_UNITS: dict[str, _dt.timedelta] = {
    "microsecond": _dt.timedelta(microseconds=1),
    "millisecond": _dt.timedelta(milliseconds=1),
    "second": _dt.timedelta(seconds=1),
    "minute": _dt.timedelta(minutes=1),
    "hour": _dt.timedelta(hours=1),
    "day": _dt.timedelta(days=1),
    "week": _dt.timedelta(weeks=1),
}
_MONTHS_PER_UNIT = {"month": 1, "quarter": 3, "year": 12}
_SUB_DAY = frozenset({"microsecond", "millisecond", "second", "minute", "hour"})


def normalize_unit(unit: Any) -> str:
    """Canonical unit name for any accepted spelling."""
    key = str(unit).strip().lower()
    try:
        return _UNIT_ALIASES[key]
    except KeyError:
        raise ExpressionError(
            f"unknown date unit {unit!r}",
            details={"hint": "use one of " + ", ".join(sorted(set(_UNIT_ALIASES.values())))},
        ) from None


def _unit_validator(index: int):
    def validate(args: list[Any]) -> str | None:
        unit = constant_string(args, index)
        if unit is not None and unit.strip().lower() not in _UNIT_ALIASES:
            return f"unknown date unit {unit!r}"
        return None

    return validate


def as_temporal(value: Any, name: str) -> _dt.date:
    """Interpret ``value`` as a date or datetime (strings are parsed, numbers are epoch seconds)."""
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return _dt.date.fromisoformat(text)
        except ValueError:
            pass
        try:
            return parse_datetime(text)
        except TypeCoercionError:
            try:
                return parse_date(text)
            except TypeCoercionError:
                raise ExpressionError(f"{name}() cannot interpret {value!r} as a date or timestamp") from None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _from_epoch(value)
    raise ExpressionError(f"{name}() expects a date or timestamp, got {type(value).__name__}")


def _from_epoch(seconds: float) -> _dt.datetime:
    if abs(seconds) > 1e11:
        seconds = seconds / 1000.0
    return _EPOCH + _dt.timedelta(seconds=seconds)


def _as_datetime(value: _dt.date) -> _dt.datetime:
    if isinstance(value, _dt.datetime):
        return value
    return _dt.datetime(value.year, value.month, value.day)


def _same_temporal(arg_types: Sequence[DataType], index: int) -> DataType:
    dtype = arg_types[index] if len(arg_types) > index else DataType.ANY
    return dtype if dtype in (DataType.DATE, DataType.DATETIME) else DataType.ANY


def add_months(value: _dt.date, months: int) -> _dt.date:
    """Shift by calendar months, clamping the day to the end of the target month."""
    total = value.year * 12 + (value.month - 1) + months
    year, month = divmod(total, 12)
    if not 1 <= year <= 9999:
        raise ExpressionError(f"date out of range after adding {months} months to {value.isoformat()}")
    day = min(value.day, calendar.monthrange(year, month + 1)[1])
    return value.replace(year=year, month=month + 1, day=day)


@scalar("now", returns=DataType.DATETIME, category="datetime", deterministic=False, aliases=("current_timestamp",))
def now() -> _dt.datetime:
    """Current time as a timezone-aware UTC timestamp."""
    return _dt.datetime.now(tz=_UTC)


@scalar("today", returns=DataType.DATE, category="datetime", deterministic=False, aliases=("current_date",))
def today() -> _dt.date:
    """Current UTC date."""
    return _dt.datetime.now(tz=_UTC).date()


@scalar(
    "date_trunc",
    "unit:string",
    "value:datetime",
    returns=lambda types: _same_temporal(types, 1),
    category="datetime",
    validator=_unit_validator(0),
)
def date_trunc(unit: Any, value: Any) -> _dt.date:
    """Truncate to the start of the unit (``week`` starts on Monday)."""
    canonical = normalize_unit(unit)
    moment = as_temporal(value, "date_trunc")
    if canonical in ("year", "quarter", "month", "week", "day"):
        day = moment.date() if isinstance(moment, _dt.datetime) else moment
        if canonical == "year":
            day = day.replace(month=1, day=1)
        elif canonical == "quarter":
            day = day.replace(month=(day.month - 1) // 3 * 3 + 1, day=1)
        elif canonical == "month":
            day = day.replace(day=1)
        elif canonical == "week":
            day = day - _dt.timedelta(days=day.weekday())
        if isinstance(moment, _dt.datetime):
            return _dt.datetime(day.year, day.month, day.day, tzinfo=moment.tzinfo)
        return day
    if not isinstance(moment, _dt.datetime):
        return moment
    if canonical == "hour":
        return moment.replace(minute=0, second=0, microsecond=0)
    if canonical == "minute":
        return moment.replace(second=0, microsecond=0)
    if canonical == "second":
        return moment.replace(microsecond=0)
    if canonical == "millisecond":
        return moment.replace(microsecond=moment.microsecond // 1000 * 1000)
    return moment


@scalar(
    "date_add",
    "value:datetime",
    "amount:number",
    "unit:string?",
    returns=lambda types: _same_temporal(types, 0),
    category="datetime",
    aliases=("dateadd", "timestampadd"),
    validator=_unit_validator(2),
)
def date_add(value: Any, amount: Any, unit: Any = "day") -> _dt.date:
    """Add ``amount`` units (default days); adding sub-day units to a date gives a timestamp."""
    canonical = normalize_unit(unit)
    moment = as_temporal(value, "date_add")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        raise ExpressionError(f"date_add() amount must be a number, got {amount!r}")
    if canonical in _MONTHS_PER_UNIT:
        if amount != int(amount):
            raise ExpressionError(f"date_add() needs a whole number of {canonical}s, got {amount!r}")
        return add_months(moment, int(amount) * _MONTHS_PER_UNIT[canonical])
    if canonical in _SUB_DAY:
        moment = _as_datetime(moment)
    try:
        return moment + _FIXED_UNITS[canonical] * amount
    except OverflowError:
        raise ExpressionError(f"date_add() result is out of range for {value!r} + {amount} {canonical}") from None


@scalar(
    "date_diff",
    "start:datetime",
    "end:datetime",
    "unit:string?",
    returns=DataType.INT,
    category="datetime",
    aliases=("datediff",),
    validator=_unit_validator(2),
)
def date_diff(start: Any, end: Any, unit: Any = "day") -> int:
    """Whole units elapsed from ``start`` to ``end`` (negative if ``end`` is earlier)."""
    canonical = normalize_unit(unit)
    first = as_temporal(start, "date_diff")
    second = as_temporal(end, "date_diff")
    if isinstance(first, _dt.datetime) or isinstance(second, _dt.datetime):
        first, second = _as_datetime(first), _as_datetime(second)
        if (first.tzinfo is None) != (second.tzinfo is None):
            first = first if first.tzinfo else first.replace(tzinfo=_UTC)
            second = second if second.tzinfo else second.replace(tzinfo=_UTC)
    if canonical in _MONTHS_PER_UNIT:
        months = (second.year - first.year) * 12 + (second.month - first.month)
        # Do not count a month that has not fully elapsed.
        if months > 0 and add_months(first, months) > second:
            months -= 1
        elif months < 0 and add_months(first, months) < second:
            months += 1
        return int(months / _MONTHS_PER_UNIT[canonical])
    delta = second - first
    step = _FIXED_UNITS[canonical]
    micros = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    step_micros = (step.days * 86_400 + step.seconds) * 1_000_000 + step.microseconds
    whole = abs(micros) // step_micros
    return whole if micros >= 0 else -whole


def _component(name: str, getter: Any, allow_time: bool = False) -> None:
    """Register a function extracting one integer component of a temporal value."""

    def extract(value: Any) -> int:
        if allow_time and isinstance(value, _dt.time):
            return getter(value)
        moment = as_temporal(value, name)
        return getter(moment)

    extract.__name__ = name
    extract.__doc__ = f"The {name.replace('_', ' ')} of a date or timestamp."
    group = "any" if allow_time else "datetime"
    scalar(name, f"value:{group}", returns=DataType.INT, category="datetime")(extract)


_component("year", lambda d: d.year)
_component("month", lambda d: d.month)
_component("day", lambda d: d.day)
_component("hour", lambda d: getattr(d, "hour", 0), allow_time=True)
_component("minute", lambda d: getattr(d, "minute", 0), allow_time=True)
_component("second", lambda d: getattr(d, "second", 0), allow_time=True)
_component("weekday", lambda d: d.weekday())
_component("day_of_year", lambda d: d.timetuple().tm_yday)
_component("week", lambda d: d.isocalendar()[1])
_component("quarter", lambda d: (d.month - 1) // 3 + 1)


_DATE_PARTS = {
    "year": lambda d: d.year,
    "isoyear": lambda d: d.isocalendar()[0],
    "quarter": lambda d: (d.month - 1) // 3 + 1,
    "month": lambda d: d.month,
    "week": lambda d: d.isocalendar()[1],
    "day": lambda d: d.day,
    "dow": lambda d: d.weekday(),
    "isodow": lambda d: d.isoweekday(),
    "doy": lambda d: d.timetuple().tm_yday,
    "hour": lambda d: getattr(d, "hour", 0),
    "minute": lambda d: getattr(d, "minute", 0),
    "second": lambda d: getattr(d, "second", 0),
    "millisecond": lambda d: getattr(d, "microsecond", 0) // 1000,
    "microsecond": lambda d: getattr(d, "microsecond", 0),
}


def _check_part(args: list[Any]) -> str | None:
    part = constant_string(args, 0)
    if part is not None and part.strip().lower() not in _DATE_PARTS and part.strip().lower() != "epoch":
        return f"unknown date part {part!r}; use one of epoch, {', '.join(_DATE_PARTS)}"
    return None


@scalar("date_part", "part:string", "value:datetime", returns=DataType.ANY, category="datetime", validator=_check_part)
def date_part(part: Any, value: Any) -> Any:
    """Extract a named field (``year``, ``dow``, ``doy``, ``epoch`` ...) from a date or timestamp."""
    key = str(part).strip().lower()
    moment = as_temporal(value, "date_part")
    if key == "epoch":
        return epoch(moment)
    try:
        return _DATE_PARTS[key](moment)
    except KeyError:
        raise ExpressionError(f"unknown date part {part!r}") from None


@scalar("months_between", "start:datetime", "end:datetime", returns=DataType.FLOAT, category="datetime")
def months_between(start: Any, end: Any) -> float:
    """Fractional number of months from ``start`` to ``end`` (whole months plus remaining days / 31)."""
    first = as_temporal(start, "months_between")
    second = as_temporal(end, "months_between")
    first_day = first.date() if isinstance(first, _dt.datetime) else first
    second_day = second.date() if isinstance(second, _dt.datetime) else second
    whole = date_diff(first_day, second_day, "month")
    remainder = second_day - add_months(first_day, whole)
    return whole + remainder.days / 31.0


def _check_strftime(args: list[Any]) -> str | None:
    fmt = constant_string(args, 1)
    if fmt is not None and "%" not in fmt:
        return f"format {fmt!r} contains no strftime directives such as %Y or %d"
    return None


@scalar("parse_date", "text:string", "format:string?", returns=DataType.DATE, category="datetime", validator=_check_strftime)
def parse_date_(text: Any, fmt: str | None = None) -> _dt.date:
    """Parse text into a date, with an optional ``strptime`` format; raises on invalid text."""
    if fmt is None:
        try:
            return parse_date(str(text))
        except TypeCoercionError:
            raise ExpressionError(f"parse_date() cannot parse {text!r} as a date") from None
    return _dt.datetime.strptime(str(text).strip(), fmt).date()


@scalar(
    "format_date",
    "value:datetime",
    "format:string",
    returns=DataType.STRING,
    category="datetime",
    aliases=("strftime",),
    validator=_check_strftime,
)
def format_date(value: Any, fmt: str) -> str:
    """Format a date or timestamp with ``strftime`` directives."""
    return as_temporal(value, "format_date").strftime(fmt)


@scalar(
    "to_timestamp",
    "value:datetime",
    "format:string?",
    returns=DataType.DATETIME,
    category="datetime",
    aliases=("to_datetime",),
    validator=_check_strftime,
)
def to_timestamp(value: Any, fmt: str | None = None) -> _dt.datetime:
    """Convert text (optionally with a ``strptime`` format), a date or epoch seconds to a timestamp."""
    if fmt is not None and isinstance(value, str):
        return _dt.datetime.strptime(value.strip(), fmt)
    return _as_datetime(as_temporal(value, "to_timestamp"))


@scalar("epoch", "value:datetime", returns=DataType.FLOAT, category="datetime", aliases=("unix_timestamp",))
def epoch(value: Any) -> float:
    """Seconds since 1970-01-01 UTC; naive timestamps are taken as UTC."""
    moment = _as_datetime(as_temporal(value, "epoch"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_UTC)
    return (moment - _EPOCH).total_seconds()


@scalar("make_date", "year:int", "month:int", "day:int", returns=DataType.DATE, category="datetime")
def make_date(year: Any, month: Any, day: Any) -> _dt.date:
    """Build a date from its components."""
    return _dt.date(int(year), int(month), int(day))


@scalar("last_day", "value:datetime", returns=DataType.DATE, category="datetime")
def last_day(value: Any) -> _dt.date:
    """Last day of the month containing the value."""
    moment = as_temporal(value, "last_day")
    day = moment.date() if isinstance(moment, _dt.datetime) else moment
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])
