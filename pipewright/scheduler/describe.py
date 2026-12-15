"""English descriptions of cron expressions.

``describe_cron("*/15 9-17 * * mon-fri")`` returns
``"Every 15 minutes, between 09:00 and 17:59, Monday through Friday"``.
The wording favours precision over elegance: every item of every field is
reflected in the output so the description can be used to double-check an
expression before deploying it.
"""

from __future__ import annotations

from . import cron_fields as cf
from .cron import CronExpression
from .tzutil import UTC, zone_name

_ORDINALS = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth"}
_DAY_TITLES = tuple(name.title() for name in cf.DAY_NAMES)
_MONTH_TITLES = tuple(name.title() for name in cf.MONTH_NAMES)
_MAX_LISTED_TIMES = 8


def join_words(words: list[str], conjunction: str = "and") -> str:
    """``["a", "b", "c"]`` -> ``"a, b and c"``."""
    if not words:
        return ""
    if len(words) == 1:
        return words[0]
    return f"{', '.join(words[:-1])} {conjunction} {words[-1]}"


def plural(count: int, unit: str) -> str:
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


def describe_cron(expression: CronExpression | str, *, include_timezone: bool = True) -> str:
    """Return a human readable sentence describing ``expression``."""
    expr = expression if isinstance(expression, CronExpression) else CronExpression(expression)
    parts = [_describe_time(expr)]
    days = _describe_days(expr)
    if days:
        parts.append(days)
    months = _describe_months(expr.months)
    if months:
        parts.append(months)
    text = ", ".join(parts)
    if include_timezone and expr.timezone is not UTC and zone_name(expr.timezone) != "UTC":
        text += f" ({zone_name(expr.timezone)})"
    return text[:1].upper() + text[1:]


def _all_single(field: cf.CronField) -> bool:
    return all(item.is_single for item in field.items)


def _clock(hour: int, minute: int, second: int | None = None) -> str:
    if second:
        return f"{hour:02d}:{minute:02d}:{second:02d}"
    return f"{hour:02d}:{minute:02d}"


def _describe_time(expr: CronExpression) -> str:
    seconds_matter = expr.has_seconds and expr.seconds.sorted_values != (0,)
    singles = _all_single(expr.minutes) and _all_single(expr.hours) and (not seconds_matter or _all_single(expr.seconds))
    if singles:
        combos = len(expr.hours.values) * len(expr.minutes.values) * len(expr.seconds.values)
        if combos <= _MAX_LISTED_TIMES:
            times = [
                _clock(h, m, s if seconds_matter else None)
                for h in expr.hours.sorted_values
                for m in expr.minutes.sorted_values
                for s in expr.seconds.sorted_values
            ]
            return "at " + join_words(times)
    pieces: list[str] = []
    if seconds_matter:
        pieces.append(_unit_phrase(expr.seconds, "second"))
    minute_phrase = _unit_phrase(expr.minutes, "minute")
    if seconds_matter and expr.minutes.is_wildcard:
        minute_phrase = ""
    if minute_phrase:
        pieces.append(minute_phrase)
    hour_phrase = _hour_phrase(expr.hours)
    if hour_phrase:
        pieces.append(hour_phrase)
    elif pieces and pieces[-1].startswith("at "):
        pieces[-1] += " past every hour"
    return ", ".join(pieces)


def _unit_phrase(field: cf.CronField, unit: str) -> str:
    """Describe a seconds or minutes field."""
    if field.is_wildcard:
        return f"every {unit}"
    values: list[str] = []
    phrases: list[str] = []
    for item in field.items:
        if item.kind == "any":
            phrases.append(f"every {plural(item.step, unit)}")
        elif item.is_single:
            values.append(str(item.start))
        elif item.step == 1:
            phrases.append(f"every {unit} from {unit} {item.start} through {item.end}")
        else:
            phrases.append(f"every {plural(item.step, unit)} from {unit} {item.start} through {item.end}")
    if values:
        label = unit if len(values) == 1 else f"{unit}s"
        phrases.insert(0, f"at {label} {join_words(values)}")
    return join_words(phrases)


def _hour_phrase(field: cf.CronField) -> str:
    if field.is_wildcard:
        return ""
    values: list[str] = []
    phrases: list[str] = []
    for item in field.items:
        assert item.start is not None and item.end is not None
        if item.kind == "any":
            phrases.append(f"every {plural(item.step, 'hour')}")
        elif item.is_single:
            values.append(_clock(item.start, 0))
        elif item.step == 1:
            phrases.append(f"between {_clock(item.start, 0)} and {_clock(item.end, 59)}")
        else:
            phrases.append(f"every {plural(item.step, 'hour')} between {_clock(item.start, 0)} and {_clock(item.end, 59)}")
    if values:
        label = "the hour starting" if len(values) == 1 else "the hours starting"
        phrases.insert(0, f"during {label} {join_words(values)}")
    return join_words(phrases)


def _describe_days(expr: CronExpression) -> str:
    dom = "" if expr.days.is_wildcard else _day_of_month_phrase(expr.days)
    dow = "" if expr.weekdays.is_wildcard else _day_of_week_phrase(expr.weekdays)
    if dom and dow:
        if expr._days_or:
            return f"{dom} or {dow}"
        return f"{dom}, if it is {dow.removeprefix('on ')}"
    return dom or dow


def _day_of_month_phrase(field: cf.CronField) -> str:
    values: list[str] = []
    phrases: list[str] = []
    for item in field.items:
        if item.kind == "any":
            phrases.append(f"every {plural(item.step, 'day')} of the month")
        elif item.kind == "last_day":
            offset = item.start or 0
            if offset:
                phrases.append(f"{plural(offset, 'day')} before the last day of the month")
            else:
                phrases.append("on the last day of the month")
        elif item.kind == "nearest_weekday":
            phrases.append(f"on the weekday nearest day {item.start} of the month")
        elif item.kind == "last_weekday":
            phrases.append("on the last weekday of the month")
        elif item.is_single:
            values.append(str(item.start))
        elif item.step == 1:
            phrases.append(f"on days {item.start} through {item.end} of the month")
        else:
            phrases.append(f"every {plural(item.step, 'day')} from day {item.start} through {item.end} of the month")
    if values:
        label = "day" if len(values) == 1 else "days"
        phrases.insert(0, f"on {label} {join_words(values)} of the month")
    return join_words(phrases)


def _day_of_week_phrase(field: cf.CronField) -> str:
    names: list[str] = []
    phrases: list[str] = []
    for item in field.items:
        if item.kind == "any":
            phrases.append(f"every {plural(item.step, 'day')} of the week starting Sunday")
        elif item.kind == "nth" and item.start is not None and item.end is not None:
            phrases.append(f"on the {_ORDINALS[item.end]} {_DAY_TITLES[item.start]} of the month")
        elif item.kind == "last_dow" and item.start is not None:
            phrases.append(f"on the last {_DAY_TITLES[item.start]} of the month")
        elif item.is_single and item.start is not None:
            names.append(_DAY_TITLES[item.start % 7])
        elif item.start is not None and item.end is not None:
            span = f"{_DAY_TITLES[item.start % 7]} through {_DAY_TITLES[item.end % 7]}"
            phrases.append(span if item.step == 1 else f"every {_ordinal_step(item.step)} day from {span}")
    if names:
        phrases.insert(0, f"on {join_words(names)}")
    return join_words(phrases, "or")


def _describe_months(field: cf.CronField) -> str:
    if field.is_wildcard:
        return ""
    names: list[str] = []
    phrases: list[str] = []
    for item in field.items:
        assert item.start is not None and item.end is not None
        if item.kind == "any":
            phrases.append(f"every {plural(item.step, 'month')}")
        elif item.is_single:
            names.append(_MONTH_TITLES[item.start - 1])
        elif item.step == 1:
            phrases.append(f"{_MONTH_TITLES[item.start - 1]} through {_MONTH_TITLES[item.end - 1]}")
        else:
            phrases.append(
                f"every {_ordinal_step(item.step)} month from {_MONTH_TITLES[item.start - 1]} "
                f"through {_MONTH_TITLES[item.end - 1]}"
            )
    if names:
        phrases.insert(0, join_words(names))
    if all(item.kind == "any" for item in field.items):
        return join_words(phrases)
    return "only in " + join_words(phrases)


def _ordinal_step(step: int) -> str:
    if step == 2:
        return "other"
    suffix = "th" if 10 <= step % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(step % 10, "th")
    return f"{step}{suffix}"

