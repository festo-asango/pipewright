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
