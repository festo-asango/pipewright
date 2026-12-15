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


def _weekday_target(base: dt.datetime, modifier: str, weekday: int, week_start: int) -> dt.datetime:
    today = _midnight(base)
    if modifier == "next":
        days = (weekday - today.weekday() - 1) % 7 + 1
        return today + dt.timedelta(days=days)
    if modifier == "last":
        days = (today.weekday() - weekday - 1) % 7 + 1
        return today - dt.timedelta(days=days)
    if modifier == "this":
        week = start_of(today, "week", week_start=week_start)
        return week + dt.timedelta(days=(weekday - week_start) % 7)
    return today + dt.timedelta(days=(weekday - today.weekday()) % 7)


def _period_start(base: dt.datetime, modifier: str, unit: str, week_start: int) -> dt.datetime:
    shift = {"this": 0, "next": 1, "last": -1, "previous": -1}[modifier]
    start = start_of(_midnight(base), unit, week_start=week_start)
    if unit == "day":
        return start + dt.timedelta(days=shift)
    if unit == "week":
        return start + dt.timedelta(weeks=shift)
    return add_months(start, shift * {"month": 1, "quarter": 3, "year": 12}[unit])


def parse_relative(text: str, now: dt.datetime | None = None, *, week_start: int = 0) -> dt.datetime:
    """Resolve a relative date phrase to a datetime.

    Supported forms (case-insensitive):

    * ``now``, ``today``, ``yesterday``, ``tomorrow``, ``noon``, ``midnight``
    * ``3 days ago``, ``an hour ago``, ``2 weeks and 3 days ago``,
      ``in 2 hours``, ``5 minutes from now``, ``+90m``, ``-1d12h``
    * ``next monday``, ``last fri``, ``this sunday`` (in the week starting
      on ``week_start``), ``monday`` (the next occurrence, today included)
    * ``this|next|last week|month|quarter|year`` (the period's first day)
    * ``start of next month``, ``end of this week``, ``end of quarter``
    * ISO dates and datetimes (``2026-03-01``, ``2026-03-01T08:30``)
    * any day-level phrase followed by a time: ``tomorrow at 9am``,
      ``next friday 17:30``, ``today noon``

    Offsets keep the time of ``now`` (month and year offsets clamp to month
    end); day-level phrases resolve to midnight unless a time is given.
    ``now`` defaults to the current local time (time-zone aware).
    """
    original = text
    phrase = " ".join(text.lower().replace(",", " ").split())
    if not phrase:
        raise ParseError("empty date phrase", text=original)
    base = _now(now)

    iso = _parse_iso(phrase, base)
    if iso is not None:
        return iso

    if phrase == "now":
        return base
    if phrase in ("noon", "midnight"):
        return _at_time(_midnight(base), _parse_clock(phrase, original))

    offset = _parse_offset(phrase, base, original)
    if offset is not None:
        return offset

    clock: dt.time | None = None
    time_match = _TIME_RE.search(phrase)
    if time_match is not None and time_match.start() > 0:
        candidate = phrase[: time_match.start()].strip()
        if _parse_day_phrase(candidate, base, week_start) is not None:
            clock = _parse_clock(time_match.group("time").strip(), original)
            phrase = candidate

    day = _parse_day_phrase(phrase, base, week_start)
    if day is None:
        raise ParseError(f"cannot understand date phrase {original!r}", text=original)
    return _at_time(day, clock) if clock is not None else day


def _at_time(day: dt.datetime, clock: dt.time) -> dt.datetime:
    return day.replace(hour=clock.hour, minute=clock.minute, second=clock.second, microsecond=0)


def _parse_iso(phrase: str, base: dt.datetime) -> dt.datetime | None:
    if not re.match(r"^\d{4}-\d{2}-\d{2}", phrase):
        return None
    try:
        value = dt.datetime.fromisoformat(phrase.upper().replace(" ", "T"))
    except ValueError:
        raise ParseError(f"invalid ISO date {phrase!r}", text=phrase) from None
    if value.tzinfo is None and base.tzinfo is not None:
        value = value.replace(tzinfo=base.tzinfo)
    return value


def _parse_offset(phrase: str, base: dt.datetime, original: str) -> dt.datetime | None:
    shorthand = _SHORTHAND_RE.match(phrase)
    if shorthand is not None:
        return _apply_offset(base, shorthand.group("body"), -1 if shorthand.group("sign") == "-" else 1, original)
    for pattern, sign in (
        (r"^(?P<body>.+?)\s+(?:ago|before now|earlier)$", -1),
        (r"^in\s+(?P<body>.+)$", 1),
        (r"^(?P<body>.+?)\s+(?:from now|later|hence)$", 1),
    ):
        match = re.match(pattern, phrase)
        if match is not None and _OFFSET_RE.match(match.group("body")):
            return _apply_offset(base, match.group("body"), sign, original)
    return None


def _parse_day_phrase(phrase: str, base: dt.datetime, week_start: int) -> dt.datetime | None:
    if phrase.removeprefix("the ") in _DAY_WORDS:
        return _midnight(base) + dt.timedelta(days=_DAY_WORDS[phrase.removeprefix("the ")])
    if phrase in _WEEKDAYS:
        return _weekday_target(base, "", _WEEKDAYS[phrase], week_start)
    boundary = re.match(r"^(?P<edge>start|beginning|end) of (?:the )?(?P<rest>.+)$", phrase)
    if boundary is not None:
        rest = boundary.group("rest")
        unit = rest.split()[-1]
        if unit not in _PERIODS:
            return None
        modifier = rest.split()[0] if len(rest.split()) == 2 else "this"
        if modifier not in ("this", "next", "last", "previous"):
            return None
        start = _period_start(base, modifier, unit, week_start)
        return start if boundary.group("edge") != "end" else end_of(start, unit, week_start=week_start)
    words = phrase.split()
    if len(words) == 2 and words[0] in ("this", "next", "last", "previous", "coming", "past"):
        modifier = {"coming": "next", "past": "last", "previous": "last"}.get(words[0], words[0])
        if words[1] in _WEEKDAYS:
            return _weekday_target(base, modifier, _WEEKDAYS[words[1]], week_start)
        if words[1] in _PERIODS:
            return _period_start(base, modifier, words[1], week_start)
    return None


_HUMAN_UNITS = (("year", "y", 365 * 86400), ("month", "mo", 30 * 86400), ("week", "w", 7 * 86400), ("day", "d", 86400),
                ("hour", "h", 3600), ("minute", "m", 60), ("second", "s", 1))


def humanize_delta(delta: dt.timedelta | float, *, precision: int = 1, short: bool = False, min_unit: str = "second") -> str:
    """Describe a duration: ``"2 hours"``, ``"1 day, 3 hours"`` or ``"1d 3h"`` with ``short``.

    ``precision`` is the number of units shown; the last shown unit is
    rounded to the nearest whole value.  Months are 30 days and years 365
    days.  The sign of ``delta`` is ignored.
    """
    if precision < 1:
        raise ConfigError("precision must be at least 1", details={"precision": precision})
    seconds = abs(delta.total_seconds() if isinstance(delta, dt.timedelta) else float(delta))
    names = [u[0] for u in _HUMAN_UNITS]
    if min_unit not in names:
        raise ConfigError(f"unknown unit {min_unit!r}; expected one of {', '.join(names)}", details={"min_unit": min_unit})
    units = _HUMAN_UNITS[: names.index(min_unit) + 1]
    start = next((i for i, unit in enumerate(units) if seconds >= unit[2]), len(units) - 1)
    if precision == 1 and start > 0:
        # 59.7 minutes reads better as "1 hour" than "60 minutes".
        size, larger = units[start][2], units[start - 1][2]
        if round(seconds / size) * size >= larger:
            start -= 1
    chosen = units[start : start + precision]
    counts: list[int] = []
    remaining = seconds
    for i, (_, _, size) in enumerate(chosen):
        count = int(round(remaining / size)) if i == len(chosen) - 1 else int(remaining // size)
        counts.append(count)
        remaining -= count * size
    for i in range(len(chosen) - 1, 0, -1):
        larger, size = chosen[i - 1][2], chosen[i][2]
        if larger % size == 0 and counts[i] * size >= larger:
            counts[i - 1] += 1
            counts[i] -= larger // size
    parts = [(name, abbrev, count) for (name, abbrev, _), count in zip(chosen, counts) if count]
    if not parts:
        name, abbrev, _ = units[-1]
        return f"0{abbrev}" if short else f"0 {pluralize(name)}"
    if short:
        return " ".join(f"{count}{abbrev}" for _, abbrev, count in parts)
    return ", ".join(f"{count} {pluralize(name, count)}" for name, _, count in parts)


def humanize_time(value: dt.datetime, now: dt.datetime | None = None, *, precision: int = 1, just_now: float = 10.0) -> str:
    """``"2 hours ago"``, ``"in 3 days"`` or ``"just now"`` (within ``just_now`` seconds).

    Naive and aware datetimes can be mixed with ``now`` only if both are of
    the same kind; when ``now`` is omitted it is chosen to match ``value``.
    """
    if now is None:
        now = dt.datetime.now(value.tzinfo) if value.tzinfo is not None else dt.datetime.now()
    seconds = (value - now).total_seconds()
    if abs(seconds) < just_now:
        return "just now"
    text = humanize_delta(dt.timedelta(seconds=seconds), precision=precision)
    return f"in {text}" if seconds > 0 else f"{text} ago"

