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
