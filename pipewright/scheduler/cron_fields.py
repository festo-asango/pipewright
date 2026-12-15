"""Parsing and evaluation of individual cron fields.

A cron expression is made of whitespace separated fields (seconds, minutes,
hours, day of month, month, day of week).  Each field is a comma separated
list of *items*:

* ``*`` or ``?`` - any value (``?`` only in the two day fields)
* ``5``, ``mon``, ``jan`` - a single value or name
* ``1-5``, ``mon-fri``, ``22-2`` - inclusive ranges, wrapping when start > end
* ``*/15``, ``10-40/10``, ``5/20`` - stepped ranges
* day of month only: ``L`` (last day), ``L-3`` (three days before the last
  day), ``15W`` (weekday nearest the 15th), ``LW`` (last weekday)
* day of week only: ``5L`` / ``friL`` (last Friday), ``fri#2`` (second
  Friday), ``L`` alone (Saturday, the last day of the week)

Day of week values use cron numbering: 0 and 7 are Sunday, 1 is Monday.
"""

from __future__ import annotations

import bisect
import calendar
import dataclasses
import datetime as _dt
import re
from typing import Iterable, Mapping

from ..core.errors import SchedulerError, suggest

MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
DAY_NAMES = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")


def _aliases(names: Iterable[str], first: int) -> dict[str, int]:
    table: dict[str, int] = {}
    for offset, name in enumerate(names):
        table[name] = first + offset
        table[name[:3]] = first + offset
    return table


MONTH_ALIASES: Mapping[str, int] = _aliases(MONTH_NAMES, 1)
DAY_ALIASES: Mapping[str, int] = _aliases(DAY_NAMES, 0)


@dataclasses.dataclass(frozen=True)
class FieldSpec:
    """Static description of one cron field position."""

    name: str
    minimum: int
    maximum: int
    aliases: Mapping[str, int] = dataclasses.field(default_factory=dict)
    special: frozenset[str] = frozenset()

    @property
    def span(self) -> int:
        return self.maximum - self.minimum + 1


SECOND = FieldSpec("second", 0, 59)
MINUTE = FieldSpec("minute", 0, 59)
HOUR = FieldSpec("hour", 0, 23)
DAY_OF_MONTH = FieldSpec("day of month", 1, 31, special=frozenset({"?", "L", "W"}))
MONTH = FieldSpec("month", 1, 12, aliases=MONTH_ALIASES)
DAY_OF_WEEK = FieldSpec("day of week", 0, 7, aliases=DAY_ALIASES, special=frozenset({"?", "L", "#"}))


@dataclasses.dataclass(frozen=True)
class FieldItem:
    """One element of a field's comma separated list.

    ``kind`` is one of ``any``, ``range`` (which also covers single values and
    steps), ``last_day``, ``nearest_weekday``, ``last_weekday``, ``nth`` and
    ``last_dow``.  ``start``/``end``/``step`` carry the numbers; for ``nth``
    ``start`` is the weekday and ``end`` the occurrence (1-5); for
    ``last_day`` ``start`` is the offset before the last day.
    """

    kind: str
    start: int | None = None
    end: int | None = None
    step: int = 1
    text: str = ""

    @property
    def is_single(self) -> bool:
        return self.kind == "range" and self.start == self.end and self.step == 1


class CronField:
    """A parsed cron field: plain values plus special day items."""

    def __init__(self, spec: FieldSpec, text: str, items: tuple[FieldItem, ...], values: frozenset[int]) -> None:
        self.spec = spec
        self.text = text
        self.items = items
        self.values = values
        self.sorted_values: tuple[int, ...] = tuple(sorted(values))
        self.specials: tuple[FieldItem, ...] = tuple(i for i in items if i.kind not in ("any", "range"))

    @property
    def is_wildcard(self) -> bool:
        """True when the field places no restriction (``*`` or ``?``)."""
        return any(item.kind == "any" and item.step == 1 for item in self.items)

    def __contains__(self, value: object) -> bool:
        return value in self.values

    def __repr__(self) -> str:
        return f"CronField({self.spec.name}={self.text!r})"

    def next_value(self, value: int) -> int | None:
        """Smallest plain value ``>= value`` or ``None``."""
        index = bisect.bisect_left(self.sorted_values, value)
        return self.sorted_values[index] if index < len(self.sorted_values) else None

    def previous_value(self, value: int) -> int | None:
        """Largest plain value ``<= value`` or ``None``."""
        index = bisect.bisect_right(self.sorted_values, value)
        return self.sorted_values[index - 1] if index else None


def parse_field(text: str, spec: FieldSpec) -> CronField:
    """Parse ``text`` according to ``spec`` and return a :class:`CronField`."""
    raw = text.strip()
    if not raw:
        raise _error(spec, text, "is empty")
    items: list[FieldItem] = []
    values: set[int] = set()
    for part in raw.split(","):
        if not part:
            raise _error(spec, text, "contains an empty list element")
        item = _parse_item(part, spec, text)
        items.append(item)
        if item.kind == "any" or item.kind == "range":
            values.update(_expand(item, spec))
    if spec is DAY_OF_WEEK:
        values = {v % 7 for v in values}
    return CronField(spec, raw, tuple(items), frozenset(values))


_NUMBER = r"(?:\d+|[a-z]+)"
_RANGE_RE = re.compile(rf"(?P<start>{_NUMBER})(?:-(?P<end>{_NUMBER}))?(?:/(?P<step>\d+))?")
_ANY_RE = re.compile(r"[*?](?:/(?P<step>\d+))?")


def _parse_item(part: str, spec: FieldSpec, text: str) -> FieldItem:
    token = part.strip().lower()
    any_match = _ANY_RE.fullmatch(token)
    if any_match:
        if token.startswith("?") and "?" not in spec.special:
            raise _error(spec, text, "does not accept '?'; it is only valid for day of month and day of week")
        step = _parse_step(any_match.group("step"), spec, text)
        return FieldItem("any", spec.minimum, spec.maximum if spec is not DAY_OF_WEEK else 6, step, part)
    if spec is DAY_OF_MONTH:
        special = _parse_dom_special(token, spec, text, part)
        if special is not None:
            return special
    if spec is DAY_OF_WEEK:
        special = _parse_dow_special(token, spec, text, part)
        if special is not None:
            return special
    match = _RANGE_RE.fullmatch(token)
    if not match:
        raise _error(spec, text, f"has an invalid element {part!r}")
    start = _value(match.group("start"), spec, text)
    end = _value(match.group("end"), spec, text) if match.group("end") else None
    step_text = match.group("step")
    step = _parse_step(step_text, spec, text)
    if end is None:
        # ``5/15`` means "from 5 to the maximum every 15"; plain ``5`` is a single value.
        end = (6 if spec is DAY_OF_WEEK else spec.maximum) if step_text else start
    return FieldItem("range", start, end, step, part)


def _parse_dom_special(token: str, spec: FieldSpec, text: str, part: str) -> FieldItem | None:
    if token == "l":
        return FieldItem("last_day", 0, None, 1, part)
    if token == "lw":
        return FieldItem("last_weekday", None, None, 1, part)
    offset = re.fullmatch(r"l-(\d+)", token)
    if offset:
        days = int(offset.group(1))
        if not 0 <= days <= 30:
            raise _error(spec, text, f"offset in {part!r} must be between 0 and 30")
        return FieldItem("last_day", days, None, 1, part)
    nearest = re.fullmatch(r"(\d+)w", token)
    if nearest:
        day = int(nearest.group(1))
        if not 1 <= day <= 31:
            raise _error(spec, text, f"day {day} in {part!r} is out of range 1-31")
        return FieldItem("nearest_weekday", day, None, 1, part)
    if "l" in token or "w" in token:
        raise _error(spec, text, f"has an invalid element {part!r}; expected L, L-n, nW or LW")
    return None


def _parse_dow_special(token: str, spec: FieldSpec, text: str, part: str) -> FieldItem | None:
    if token == "l":
        return FieldItem("range", 6, 6, 1, part)
    nth = re.fullmatch(rf"({_NUMBER})#(\d+)", token)
    if nth:
        day = _value(nth.group(1), spec, text) % 7
        occurrence = int(nth.group(2))
        if not 1 <= occurrence <= 5:
            raise _error(spec, text, f"occurrence in {part!r} must be between 1 and 5")
        return FieldItem("nth", day, occurrence, 1, part)
    if "#" in token:
        raise _error(spec, text, f"has an invalid element {part!r}; expected weekday#n such as fri#2")
    last = re.fullmatch(rf"({_NUMBER})l", token)
    if last:
        return FieldItem("last_dow", _value(last.group(1), spec, text) % 7, None, 1, part)
    return None


def _parse_step(raw: str | None, spec: FieldSpec, text: str) -> int:
    if raw is None:
        return 1
    step = int(raw)
    if step < 1:
        raise _error(spec, text, f"has step {step}; steps must be at least 1")
    if step > spec.span:
        raise _error(spec, text, f"has step {step} larger than the {spec.name} range {spec.minimum}-{spec.maximum}")
    return step


def _value(raw: str, spec: FieldSpec, text: str) -> int:
    if raw.isdigit():
        value = int(raw)
        if not spec.minimum <= value <= spec.maximum:
            raise _error(spec, text, f"value {value} is out of range {spec.minimum}-{spec.maximum}")
        return value
    if raw in spec.aliases:
        return spec.aliases[raw]
    if not spec.aliases:
        raise _error(spec, text, f"expects numbers, got {raw!r}")
    hint = suggest(raw, list(spec.aliases))
    message = f"has unknown name {raw!r}"
    if hint:
        message += f"; did you mean {hint!r}?"
    raise _error(spec, text, message)


def _expand(item: FieldItem, spec: FieldSpec) -> list[int]:
    assert item.start is not None and item.end is not None
    if item.start <= item.end:
        return list(range(item.start, item.end + 1, item.step))
    upper = 6 if spec is DAY_OF_WEEK else spec.maximum
    sequence = list(range(item.start, upper + 1)) + list(range(spec.minimum, item.end + 1))
    return sequence[:: item.step]


def _error(spec: FieldSpec, text: str, problem: str) -> SchedulerError:
    return SchedulerError(f"{spec.name} field {text.strip()!r} {problem}", details={"field": spec.name, "value": text})


def cron_weekday(day: _dt.date) -> int:
    """Weekday in cron numbering (Sunday = 0)."""
    return (day.weekday() + 1) % 7


def last_day_of_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def nearest_weekday(year: int, month: int, day: int) -> int | None:
    """Day of the Monday-Friday date nearest to ``day`` within the month."""
    last = last_day_of_month(year, month)
    if day > last:
        return None
    weekday = _dt.date(year, month, day).weekday()
    if weekday == 5:  # Saturday: prefer Friday unless that leaves the month
        return day - 1 if day > 1 else day + 2
    if weekday == 6:  # Sunday: prefer Monday unless that leaves the month
        return day + 1 if day < last else day - 2
    return day


def last_weekday_of_month(year: int, month: int) -> int:
    day = last_day_of_month(year, month)
    while _dt.date(year, month, day).weekday() >= 5:
        day -= 1
    return day


def nth_weekday_of_month(year: int, month: int, weekday: int, occurrence: int) -> int | None:
    """Day of the ``occurrence``-th cron ``weekday`` in the month, or ``None``."""
    first = cron_weekday(_dt.date(year, month, 1))
    day = 1 + (weekday - first) % 7 + 7 * (occurrence - 1)
    return day if day <= last_day_of_month(year, month) else None


def last_dow_of_month(year: int, month: int, weekday: int) -> int:
    last = last_day_of_month(year, month)
    offset = (cron_weekday(_dt.date(year, month, last)) - weekday) % 7
    return last - offset


def day_of_month_days(field: CronField, year: int, month: int) -> set[int]:
    """Days of the month selected by a day-of-month field."""
    last = last_day_of_month(year, month)
    days = {d for d in field.values if d <= last}
    for item in field.specials:
        if item.kind == "last_day":
            candidate = last - (item.start or 0)
            if candidate >= 1:
                days.add(candidate)
        elif item.kind == "nearest_weekday" and item.start is not None:
            nearest = nearest_weekday(year, month, item.start)
            if nearest is not None:
                days.add(nearest)
        elif item.kind == "last_weekday":
            days.add(last_weekday_of_month(year, month))
    return days


def day_of_week_days(field: CronField, year: int, month: int) -> set[int]:
    """Days of the month selected by a day-of-week field."""
    last = last_day_of_month(year, month)
    first_weekday = cron_weekday(_dt.date(year, month, 1))
    days = {d for d in range(1, last + 1) if (first_weekday + d - 1) % 7 in field.values}
    for item in field.specials:
        if item.kind == "nth" and item.start is not None and item.end is not None:
            day = nth_weekday_of_month(year, month, item.start, item.end)
            if day is not None:
                days.add(day)
        elif item.kind == "last_dow" and item.start is not None:
            days.add(last_dow_of_month(year, month, item.start))
    return days
