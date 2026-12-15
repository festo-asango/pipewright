"""Relative date phrases ("3 days ago", "next monday") and human-friendly time differences.

:func:`parse_relative` turns a phrase into a datetime anchored at ``now``;
:func:`humanize_time` goes the other way and renders ``"2 hours ago"`` or
``"in 3 days"``.
"""

from __future__ import annotations

import datetime as dt
import re

from ..core.errors import ConfigError
from .dates import UNIT_ALIASES, add_months, end_of, start_of
from .errors import ParseError
from .inflect import pluralize

__all__ = ["humanize_delta", "humanize_time", "parse_relative"]

_WEEKDAY_NAMES = ("monday mon", "tuesday tue tues", "wednesday wed", "thursday thu thur thurs", "friday fri", "saturday sat",
                  "sunday sun")
_WEEKDAYS = {name: index for index, names in enumerate(_WEEKDAY_NAMES) for name in names.split()}
_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                 "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "couple": 2, "couple of": 2, "a couple of": 2}
_UNIT_ALIASES = {**UNIT_ALIASES, "fortnight": "fortnights", "fortnights": "fortnights"}
_PERIODS = ("day", "week", "month", "quarter", "year")
_DAY_WORDS = {"today": 0, "tonight": 0, "yesterday": -1, "tomorrow": 1, "day before yesterday": -2, "day after tomorrow": 2}

_AMOUNT_WORDS = "a couple of|couple of|couple|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
_AMOUNT = rf"(?:(?P<num>\d+(?:\.\d+)?)\s*|(?<![a-z])(?P<word>{_AMOUNT_WORDS})\s+)"
_OFFSET_PART_RE = re.compile(rf"{_AMOUNT}(?P<unit>[a-z]+)")
_OFFSET_RE = re.compile(rf"^(?:(?:\d+(?:\.\d+)?\s*|(?:{_AMOUNT_WORDS})\s+)[a-z]+(?:\s*,\s*|\s+and\s+|\s+)?)+$")
_SHORTHAND_RE = re.compile(r"^(?P<sign>[+-])\s*(?P<body>(?:\d+(?:\.\d+)?\s*[a-z]+\s*)+)$")
_TIME_RE = re.compile(r"(?:\s+at)?\s+(?P<time>noon|midnight|\d{1,2}(?::\d{2}(?::\d{2})?)?\s*(?:am|pm)?)$")


def _now(now: dt.datetime | None) -> dt.datetime:
    return now if now is not None else dt.datetime.now().astimezone()


def _midnight(value: dt.datetime) -> dt.datetime:
    return value.replace(hour=0, minute=0, second=0, microsecond=0)


def _parse_clock(text: str, original: str) -> dt.time:
    if text == "noon":
        return dt.time(12)
    if text == "midnight":
        return dt.time(0)
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?\s*(am|pm)?", text)
    if match is None:
        raise ParseError(f"cannot parse time {text!r}", text=original)
    hour, minute, second = int(match.group(1)), int(match.group(2) or 0), int(match.group(3) or 0)
    meridiem = match.group(4)
    if meridiem:
        if not 1 <= hour <= 12:
            raise ParseError(f"invalid 12-hour time {text!r}", text=original)
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    elif match.group(2) is None:
        raise ParseError(f"ambiguous time {text!r}; use '9am' or '09:00'", text=original)
    if hour > 23 or minute > 59 or second > 59:
        raise ParseError(f"invalid time {text!r}", text=original)
    return dt.time(hour, minute, second)


def _apply_offset(base: dt.datetime, body: str, sign: int, original: str) -> dt.datetime:
    result = base
    matched = False
    for part in _OFFSET_PART_RE.finditer(body):
        matched = True
        number = part.group("num")
        amount = (float(number) if number is not None else _NUMBER_WORDS[part.group("word")]) * sign
        unit = _UNIT_ALIASES.get(part.group("unit"))
        if unit is None:
            raise ParseError(f"unknown time unit {part.group('unit')!r}", text=original)
        if unit in ("months", "quarters", "years"):
            if amount != int(amount):
                raise ParseError(f"fractional {unit} are not supported", text=original)
            months = int(amount) * {"months": 1, "quarters": 3, "years": 12}[unit]
            result = add_months(result, months)
        elif unit == "fortnights":
            result += dt.timedelta(weeks=2 * amount)
        else:
            result += dt.timedelta(**{unit: amount})
    if not matched:
        raise ParseError(f"cannot parse offset in {original!r}", text=original)
    return result
